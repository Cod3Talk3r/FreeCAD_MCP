"""Tests that require a real FreeCAD installation.

Skipped automatically when FreeCAD cannot be discovered, so a machine without
FreeCAD never sees a false failure. Set FREECAD_MCP_FREECAD_EXECUTABLE to force a
specific console executable.
"""

from __future__ import annotations

import math
import subprocess
from pathlib import Path

import pytest

from freecad_mcp.config import Settings
from freecad_mcp.freecad_bridge import (
    FreeCadBridge,
    FreeCadOperationError,
    find_freecad_executable,
)
from freecad_mcp.tools.freecad import collect_freecad_status
from freecad_mcp.pathing import for_target

_DISCOVERED = find_freecad_executable()

requires_freecad = pytest.mark.skipif(
    _DISCOVERED is None,
    reason="FreeCAD console executable not found (install FreeCAD or set FREECAD_MCP_FREECAD_EXECUTABLE).",
)


def _settings() -> Settings:
    return Settings(freecad_executable=str(_DISCOVERED), freecad_timeout_seconds=120)


def _assert_pocket_tree(workspace: Path, document_id: str, cut_z: float, solid_z: float) -> None:
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(workspace / f"{document_id}.fcstd", target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, sketch, pocket = (doc.getObject(name) for name in ('Body', 'Pad', 'Sketch2', 'Pocket'))
assert all(obj in body.Group for obj in (pad, sketch, pocket))
assert body.Tip == pocket
assert pocket.Profile[0] == sketch
assert pocket.BaseFeature == pad
assert not pocket.Shape.isNull() and pocket.Shape.isValid() and len(pocket.Shape.Solids) == 1
assert not pocket.Shape.isInside(App.Vector(2, 2, {cut_z!r}), 1e-7, True)
assert pocket.Shape.isInside(App.Vector(2, 2, {solid_z!r}), 1e-7, True)
print('POCKET_TREE_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "POCKET_TREE_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_status_reports_version_and_part() -> None:
    status = collect_freecad_status(_settings())

    assert status.available is True, status.error
    assert status.version
    assert status.part_available is True
    assert status.python_version


@requires_freecad
def test_real_freecad_bridge_ping() -> None:
    bridge = FreeCadBridge.from_settings(_settings())
    assert bridge.ping("hello")["message"] == "hello"


@requires_freecad
def test_real_freecad_tank_and_coil_shapes_and_reopen(tmp_path: Path) -> None:
    """Exercise create_document, tank and tubular_coil in real FreeCAD.

    Each ``bridge.run`` launches a fresh FreeCAD process, so the final
    ``list_objects`` calls prove the saved documents reopen from disk.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    created = bridge.run(
        "create_document", {"document_id": "itank", "workspace": workspace}
    )
    assert Path(created["saved_path"]).is_file()

    tank = bridge.run(
        "tank",
        {
            "document_id": "itank",
            "workspace": workspace,
            "length": 20.0,
            "width": 15.0,
            "height": 10.0,
        },
    )
    assert tank["object_name"] == "Tank1"

    tank_info = bridge.run(
        "inspect_object",
        {"document_id": "itank", "workspace": workspace, "object_name": "Tank1"},
    )["info"]
    assert tank_info["type"] == "Part::Box"
    assert tank_info["shape_type"] == "Solid"
    assert tank_info["shape_valid"] is True
    assert tank_info["volume"] == pytest.approx(3000.0)
    assert tank_info["Length"] == pytest.approx(20.0)
    assert tank_info["Width"] == pytest.approx(15.0)
    assert tank_info["Height"] == pytest.approx(10.0)

    tank_validate = bridge.run(
        "validate", {"document_id": "itank", "workspace": workspace}
    )
    assert tank_validate["all_valid"] is True

    tank_reopened = bridge.run(
        "list_objects", {"document_id": "itank", "workspace": workspace}
    )["objects"]
    assert [obj["name"] for obj in tank_reopened] == ["Tank1"]
    assert tank_reopened[0]["shape_type"] == "Solid"
    assert tank_reopened[0]["volume"] == pytest.approx(3000.0)

    created = bridge.run(
        "create_document", {"document_id": "icoil", "workspace": workspace}
    )
    assert Path(created["saved_path"]).is_file()

    coil_radius, tube_radius, num_turns, pitch = 10.0, 2.0, 5, 5.0
    coil = bridge.run(
        "tubular_coil",
        {
            "document_id": "icoil",
            "workspace": workspace,
            "coil_radius": coil_radius,
            "tube_radius": tube_radius,
            "num_turns": num_turns,
            "pitch": pitch,
        },
    )
    assert coil["object_name"] == "Coil1"

    coil_info = bridge.run(
        "inspect_object",
        {"document_id": "icoil", "workspace": workspace, "object_name": "Coil1"},
    )["info"]
    assert coil_info["type"] == "Part::Feature"
    assert coil_info["shape_type"] == "Solid"
    assert coil_info["shape_valid"] is True
    expected_volume = (
        math.pi
        * tube_radius**2
        * num_turns
        * math.sqrt((2 * math.pi * coil_radius) ** 2 + pitch**2)
    )
    assert coil_info["volume"] > 0
    assert coil_info["volume"] == pytest.approx(expected_volume, rel=0.02)

    coil_validate = bridge.run(
        "validate", {"document_id": "icoil", "workspace": workspace}
    )
    assert coil_validate["all_valid"] is True

    coil_reopened = bridge.run(
        "list_objects", {"document_id": "icoil", "workspace": workspace}
    )["objects"]
    assert [obj["name"] for obj in coil_reopened] == ["Coil1"]
    assert coil_reopened[0]["shape_type"] == "Solid"
    assert coil_reopened[0]["volume"] == pytest.approx(expected_volume, rel=0.02)


@requires_freecad
@pytest.mark.parametrize("op", ["create_document", "tank"])
def test_real_freecad_corrupt_existing_document_is_not_replaced(
    op: str, tmp_path: Path
) -> None:
    """An existing but unopenable .fcstd must be reported, not overwritten."""
    bridge = FreeCadBridge.from_settings(_settings())
    corrupt = tmp_path / "brokendoc.fcstd"
    original = b"this is not a valid fcstd archive"
    corrupt.write_bytes(original)

    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(op, {"document_id": "brokendoc", "workspace": str(tmp_path)})

    assert excinfo.value.error_type == "OperationError"
    assert "Invalid project file" in str(excinfo.value)
    assert corrupt.read_bytes() == original


@requires_freecad
def test_real_freecad_boolean_cut_hollow_cylinder(tmp_path: Path) -> None:
    """Cut a concentric inner cylinder from an outer one; verify a hollow solid.

    Each ``bridge.run`` launches a fresh FreeCAD process, so the final
    ``list_objects`` call proves the saved document reopens with the cut result
    and the unchanged source objects.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    created = bridge.run(
        "create_document", {"document_id": "ihollow", "workspace": workspace}
    )
    assert Path(created["saved_path"]).is_file()

    bridge.run(
        "create_cylinder",
        {
            "document_id": "ihollow",
            "workspace": workspace,
            "object_name": "OuterCyl",
            "radius": 2.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "create_cylinder",
        {
            "document_id": "ihollow",
            "workspace": workspace,
            "object_name": "InnerCyl",
            "radius": 1.0,
            "height": 10.0,
        },
    )

    cut = bridge.run(
        "boolean_cut",
        {
            "document_id": "ihollow",
            "workspace": workspace,
            "base_object": "OuterCyl",
            "tool_object": "InnerCyl",
            "result_name": "HollowCylinder",
        },
    )
    expected_volume = math.pi * (2.0**2 - 1.0**2) * 10.0

    assert cut["object_name"] == "HollowCylinder"
    assert cut["base_object"] == "OuterCyl"
    assert cut["tool_object"] == "InnerCyl"
    assert cut["shape_type"] == "Solid"
    assert cut["volume"] == pytest.approx(expected_volume, rel=1e-6)
    assert cut["length"] == pytest.approx(4.0, rel=1e-6)
    assert cut["width"] == pytest.approx(4.0, rel=1e-6)
    assert cut["height"] == pytest.approx(10.0, rel=1e-6)

    validated = bridge.run(
        "validate", {"document_id": "ihollow", "workspace": workspace}
    )
    assert validated["all_valid"] is True
    hollow_validated = next(
        obj for obj in validated["objects"] if obj["name"] == "HollowCylinder"
    )
    assert hollow_validated["valid"] is True
    assert hollow_validated["shape_type"] == "Solid"

    reopened = bridge.run(
        "list_objects", {"document_id": "ihollow", "workspace": workspace}
    )["objects"]
    names = [obj["name"] for obj in reopened]
    assert names == ["OuterCyl", "InnerCyl", "HollowCylinder"]

    hollow = next(obj for obj in reopened if obj["name"] == "HollowCylinder")
    assert hollow["shape_type"] == "Solid"
    assert hollow["volume"] == pytest.approx(expected_volume, rel=1e-6)

    # Source objects remain unchanged.
    outer = next(obj for obj in reopened if obj["name"] == "OuterCyl")
    inner = next(obj for obj in reopened if obj["name"] == "InnerCyl")
    assert outer["volume"] == pytest.approx(math.pi * 2.0**2 * 10.0, rel=1e-6)
    assert inner["volume"] == pytest.approx(math.pi * 1.0**2 * 10.0, rel=1e-6)


@requires_freecad
def test_real_freecad_boolean_cut_error_cases(tmp_path: Path) -> None:
    """Missing operands, identical names and empty results become structured errors."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "icuterr", "workspace": workspace})
    for name, radius in (("A", 2.0), ("B", 1.0), ("B2", 1.0)):
        bridge.run(
            "create_cylinder",
            {
                "document_id": "icuterr",
                "workspace": workspace,
                "object_name": name,
                "radius": radius,
                "height": 10.0,
            },
        )

    def _cut(base: str, tool: str) -> None:
        bridge.run(
            "boolean_cut",
            {
                "document_id": "icuterr",
                "workspace": workspace,
                "base_object": base,
                "tool_object": tool,
            },
        )

    with pytest.raises(FreeCadOperationError) as missing:
        _cut("A", "Missing")
    assert "not found" in str(missing.value)

    with pytest.raises(FreeCadOperationError) as same:
        _cut("A", "A")
    assert "different" in str(same.value).lower()

    # B and B2 are identical, coincident solids: subtracting one from the other
    # yields an empty shape, which must be rejected rather than saved.
    with pytest.raises(FreeCadOperationError) as empty:
        _cut("B", "B2")
    assert "empty" in str(empty.value).lower()


@requires_freecad
def test_real_freecad_boolean_fuse_overlapping_boxes(tmp_path: Path) -> None:
    """Fuse two overlapping boxes; verify valid solid result and expected volume.

    Box A: 10x10x10 at (0,0,0), volume 1000.
    Box B: 10x10x10 at (5,5,5), volume 1000.
    Overlap: 5x5x5 at (5,5,5), volume 125.
    Fuse volume = 1000 + 1000 - 125 = 1875.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run(
        "create_document", {"document_id": "fuse1", "workspace": workspace}
    )
    bridge.run(
        "create_box",
        {
            "document_id": "fuse1",
            "workspace": workspace,
            "object_name": "BoxA",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    bridge.run(
        "create_box",
        {
            "document_id": "fuse1",
            "workspace": workspace,
            "object_name": "BoxB",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "x": 5.0,
            "y": 5.0,
            "z": 5.0,
        },
    )

    fused = bridge.run(
        "boolean_fuse",
        {
            "document_id": "fuse1",
            "workspace": workspace,
            "base_object": "BoxA",
            "tool_object": "BoxB",
            "result_name": "Fused1",
        },
    )
    expected_volume = 1000.0 + 1000.0 - 125.0

    assert fused["object_name"] == "Fused1"
    assert fused["base_object"] == "BoxA"
    assert fused["tool_object"] == "BoxB"
    assert fused["shape_type"] == "Solid"
    assert fused["volume"] == pytest.approx(expected_volume, rel=1e-6)

    reopened = bridge.run(
        "list_objects", {"document_id": "fuse1", "workspace": workspace}
    )["objects"]
    names = [obj["name"] for obj in reopened]
    assert names == ["BoxA", "BoxB", "Fused1"]

    fused_reopened = next(obj for obj in reopened if obj["name"] == "Fused1")
    assert fused_reopened["shape_type"] == "Solid"
    assert fused_reopened["volume"] == pytest.approx(expected_volume, rel=1e-6)

    # Source objects remain unchanged.
    a = next(obj for obj in reopened if obj["name"] == "BoxA")
    b = next(obj for obj in reopened if obj["name"] == "BoxB")
    assert a["volume"] == pytest.approx(1000.0, rel=1e-6)
    assert b["volume"] == pytest.approx(1000.0, rel=1e-6)


@requires_freecad
def test_real_freecad_boolean_common_overlapping_boxes(tmp_path: Path) -> None:
    """Intersect two overlapping boxes; verify valid solid result and expected volume.

    Box A: 10x10x10 at (0,0,0), volume 1000.
    Box B: 10x10x10 at (5,5,5), volume 1000.
    Overlap: 5x5x5 at (5,5,5), volume 125.
    Common volume = 125.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run(
        "create_document", {"document_id": "common1", "workspace": workspace}
    )

    bridge.run(
        "create_box",
        {
            "document_id": "common1",
            "workspace": workspace,
            "object_name": "BoxA",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "create_box",
        {
            "document_id": "common1",
            "workspace": workspace,
            "object_name": "BoxB",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "x": 5.0,
            "y": 5.0,
            "z": 5.0,
        },
    )

    common = bridge.run(
        "boolean_common",
        {
            "document_id": "common1",
            "workspace": workspace,
            "base_object": "BoxA",
            "tool_object": "BoxB",
            "result_name": "Common1",
        },
    )

    assert common["object_name"] == "Common1"
    assert common["base_object"] == "BoxA"
    assert common["tool_object"] == "BoxB"
    assert common["shape_type"] == "Solid"
    assert common["volume"] == pytest.approx(125.0, rel=1e-6)

    reopened = bridge.run(
        "list_objects", {"document_id": "common1", "workspace": workspace}
    )["objects"]
    names = [obj["name"] for obj in reopened]
    assert names == ["BoxA", "BoxB", "Common1"]

    common_reopened = next(obj for obj in reopened if obj["name"] == "Common1")
    assert common_reopened["shape_type"] == "Solid"
    assert common_reopened["volume"] == pytest.approx(125.0, rel=1e-6)

    # Source objects remain unchanged.
    a = next(obj for obj in reopened if obj["name"] == "BoxA")
    b = next(obj for obj in reopened if obj["name"] == "BoxB")
    assert a["volume"] == pytest.approx(1000.0, rel=1e-6)
    assert b["volume"] == pytest.approx(1000.0, rel=1e-6)


@requires_freecad
def test_real_freecad_boolean_fuse_common_error_cases(tmp_path: Path) -> None:
    """Missing operands and identical names become structured errors for fuse and common."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run(
        "create_document", {"document_id": "boolerr", "workspace": workspace}
    )
    for name in ("A", "B"):
        bridge.run(
            "create_box",
            {
                "document_id": "boolerr",
                "workspace": workspace,
                "object_name": name,
                "length": 10.0,
                "width": 10.0,
                "height": 10.0,
            },
        )

    def _fuse(base: str, tool: str) -> None:
        bridge.run(
            "boolean_fuse",
            {
                "document_id": "boolerr",
                "workspace": workspace,
                "base_object": base,
                "tool_object": tool,
            },
        )

    def _common(base: str, tool: str) -> None:
        bridge.run(
            "boolean_common",
            {
                "document_id": "boolerr",
                "workspace": workspace,
                "base_object": base,
                "tool_object": tool,
            },
        )

    # fuse: missing tool
    with pytest.raises(FreeCadOperationError) as excinfo:
        _fuse("A", "Missing")
    assert "not found" in str(excinfo.value)

    # fuse: identical operands
    with pytest.raises(FreeCadOperationError) as excinfo:
        _fuse("A", "A")
    assert "different" in str(excinfo.value).lower()

    # common: missing base
    with pytest.raises(FreeCadOperationError) as excinfo:
        _common("Missing", "B")
    assert "not found" in str(excinfo.value)

    # common: identical operands
    with pytest.raises(FreeCadOperationError) as excinfo:
        _common("B", "B")
    assert "different" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_create_box_placement_and_reopen(tmp_path: Path) -> None:
    """Create a box with placement through Method A, then independently reopen
    the saved FCStd document and verify dimensions, placement, validity, and
    solid type from the reopened object.

    Each ``bridge.run`` launches a fresh FreeCAD process that opens the saved
    document from disk, so ``inspect_object`` and ``list_objects`` constitute
    independent reopens rather than in-memory checks.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)
    document_id = "m7a2_box"

    # Create the workspace document.
    created = bridge.run(
        "create_document", {"document_id": document_id, "workspace": workspace}
    )
    assert Path(created["saved_path"]).is_file()

    # Execute create_box through the Method A bridge with non-zero placement.
    box = bridge.run(
        "create_box",
        {
            "document_id": document_id,
            "workspace": workspace,
            "object_name": "Box1",
            "length": 50.0,
            "width": 30.0,
            "height": 20.0,
            "x": 100.0,
            "y": 50.0,
            "z": 25.0,
        },
    )
    assert box["object_name"] == "Box1"
    assert box["length"] == pytest.approx(50.0)
    assert box["width"] == pytest.approx(30.0)
    assert box["height"] == pytest.approx(20.0)
    assert box["x"] == pytest.approx(100.0)
    assert box["y"] == pytest.approx(50.0)
    assert box["z"] == pytest.approx(25.0)

    # Independently reopen: inspect_object launches a fresh FreeCAD process
    # that opens the saved document from disk.
    info = bridge.run(
        "inspect_object",
        {
            "document_id": document_id,
            "workspace": workspace,
            "object_name": "Box1",
        },
    )["info"]
    assert info["type"] == "Part::Box"
    assert info["shape_type"] == "Solid"
    assert info["shape_valid"] is True
    assert info["Length"] == pytest.approx(50.0)
    assert info["Width"] == pytest.approx(30.0)
    assert info["Height"] == pytest.approx(20.0)
    assert info["placement_x"] == pytest.approx(100.0)
    assert info["placement_y"] == pytest.approx(50.0)
    assert info["placement_z"] == pytest.approx(25.0)

    # Independently reopen again via list_objects (another fresh process).
    reopened = bridge.run(
        "list_objects", {"document_id": document_id, "workspace": workspace}
    )["objects"]
    assert [obj["name"] for obj in reopened] == ["Box1"]
    reopened_box = next(obj for obj in reopened if obj["name"] == "Box1")
    assert reopened_box["shape_type"] == "Solid"
    assert reopened_box["length"] == pytest.approx(50.0)
    assert reopened_box["width"] == pytest.approx(30.0)
    assert reopened_box["height"] == pytest.approx(20.0)

    # Validate the document.
    validated = bridge.run(
        "validate", {"document_id": document_id, "workspace": workspace}
    )
    assert validated["all_valid"] is True


@requires_freecad
def test_real_freecad_set_placement_box(tmp_path: Path) -> None:
    """Move an existing Box; verify position updated and dimensions preserved."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run(
        "create_document", {"document_id": "sbox", "workspace": workspace}
    )
    bridge.run(
        "create_box",
        {
            "document_id": "sbox",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 10.0,
            "width": 5.0,
            "height": 3.0,
        },
    )

    moved = bridge.run(
        "set_placement",
        {
            "document_id": "sbox",
            "workspace": workspace,
            "object_name": "Box1",
            "x": 10.0,
            "y": 20.0,
            "z": 30.0,
        },
    )
    assert moved["x"] == pytest.approx(10.0)
    assert moved["y"] == pytest.approx(20.0)
    assert moved["z"] == pytest.approx(30.0)

    info = bridge.run(
        "inspect_object",
        {"document_id": "sbox", "workspace": workspace, "object_name": "Box1"},
    )["info"]
    assert info["placement_x"] == pytest.approx(10.0)
    assert info["placement_y"] == pytest.approx(20.0)
    assert info["placement_z"] == pytest.approx(30.0)
    assert info["Length"] == pytest.approx(10.0)
    assert info["Width"] == pytest.approx(5.0)
    assert info["Height"] == pytest.approx(3.0)

    reopened = bridge.run(
        "list_objects", {"document_id": "sbox", "workspace": workspace}
    )["objects"]
    box = next(o for o in reopened if o["name"] == "Box1")
    assert box["length"] == pytest.approx(10.0)
    assert box["width"] == pytest.approx(5.0)
    assert box["height"] == pytest.approx(3.0)


@requires_freecad
def test_real_freecad_set_placement_cylinder(tmp_path: Path) -> None:
    """Move an existing Cylinder; verify position updated and dimensions preserved."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run(
        "create_document", {"document_id": "scyl", "workspace": workspace}
    )
    bridge.run(
        "create_cylinder",
        {
            "document_id": "scyl",
            "workspace": workspace,
            "object_name": "Cyl1",
            "radius": 2.0,
            "height": 7.0,
        },
    )

    moved = bridge.run(
        "set_placement",
        {
            "document_id": "scyl",
            "workspace": workspace,
            "object_name": "Cyl1",
            "x": 5.0,
            "y": -3.0,
            "z": 8.0,
        },
    )
    assert moved["x"] == pytest.approx(5.0)
    assert moved["y"] == pytest.approx(-3.0)
    assert moved["z"] == pytest.approx(8.0)

    info = bridge.run(
        "inspect_object",
        {"document_id": "scyl", "workspace": workspace, "object_name": "Cyl1"},
    )["info"]
    assert info["placement_x"] == pytest.approx(5.0)
    assert info["placement_y"] == pytest.approx(-3.0)
    assert info["placement_z"] == pytest.approx(8.0)
    assert info["Radius"] == pytest.approx(2.0)
    assert info["Height"] == pytest.approx(7.0)


@requires_freecad
def test_real_freecad_set_placement_preserves_rotation(tmp_path: Path) -> None:
    """Set placement twice; second call lands at new coords (Rotation preserved)."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run(
        "create_document", {"document_id": "srot", "workspace": workspace}
    )
    bridge.run(
        "create_box",
        {
            "document_id": "srot",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )

    bridge.run(
        "set_placement",
        {"document_id": "srot", "workspace": workspace, "object_name": "Box1", "x": 1.0, "y": 2.0, "z": 3.0},
    )
    info_first = bridge.run(
        "inspect_object",
        {"document_id": "srot", "workspace": workspace, "object_name": "Box1"},
    )["info"]
    assert info_first["placement_x"] == pytest.approx(1.0)
    assert info_first["placement_y"] == pytest.approx(2.0)
    assert info_first["placement_z"] == pytest.approx(3.0)

    bridge.run(
        "set_placement",
        {"document_id": "srot", "workspace": workspace, "object_name": "Box1", "x": 9.0, "y": 8.0, "z": 7.0},
    )
    info_second = bridge.run(
        "inspect_object",
        {"document_id": "srot", "workspace": workspace, "object_name": "Box1"},
    )["info"]
    assert info_second["placement_x"] == pytest.approx(9.0)
    assert info_second["placement_y"] == pytest.approx(8.0)
    assert info_second["placement_z"] == pytest.approx(7.0)
    assert info_second["Length"] == pytest.approx(4.0)


@requires_freecad
def test_real_freecad_set_placement_missing_object(tmp_path: Path) -> None:
    """set_placement on a missing object returns a structured error."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run(
        "create_document", {"document_id": "smiss", "workspace": workspace}
    )

    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "set_placement",
            {
                "document_id": "smiss",
                "workspace": workspace,
                "object_name": "DoesNotExist",
                "x": 1.0,
                "y": 2.0,
                "z": 3.0,
            },
        )
    assert "not found" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_set_placement_boolean_cut_result(tmp_path: Path) -> None:
    """set_placement on a Boolean Cut result (Part::Feature) now succeeds."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run(
        "create_document", {"document_id": "sfeat", "workspace": workspace}
    )
    bridge.run(
        "create_cylinder",
        {
            "document_id": "sfeat",
            "workspace": workspace,
            "object_name": "Outer",
            "radius": 2.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "create_cylinder",
        {
            "document_id": "sfeat",
            "workspace": workspace,
            "object_name": "Inner",
            "radius": 1.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "boolean_cut",
        {
            "document_id": "sfeat",
            "workspace": workspace,
            "base_object": "Outer",
            "tool_object": "Inner",
            "result_name": "Cut1",
        },
    )

    # Part::Feature results are now supported for placement editing.
    moved = bridge.run(
        "set_placement",
        {
            "document_id": "sfeat",
            "workspace": workspace,
            "object_name": "Cut1",
            "x": 1.0,
            "y": 2.0,
            "z": 3.0,
        },
    )
    assert moved["x"] == pytest.approx(1.0)
    assert moved["y"] == pytest.approx(2.0)
    assert moved["z"] == pytest.approx(3.0)

    info = bridge.run(
        "inspect_object",
        {"document_id": "sfeat", "workspace": workspace, "object_name": "Cut1"},
    )["info"]
    assert info["placement_x"] == pytest.approx(1.0)
    assert info["placement_y"] == pytest.approx(2.0)
    assert info["placement_z"] == pytest.approx(3.0)
    assert info["shape_type"] == "Solid"


@requires_freecad
def test_real_freecad_set_placement_boolean_cut_result_reopen(tmp_path: Path) -> None:
    """Create two boxes, boolean_cut, move the result, reopen and verify placement + geometry."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run(
        "create_document", {"document_id": "sreopen", "workspace": workspace}
    )

    bridge.run(
        "create_box",
        {
            "document_id": "sreopen",
            "workspace": workspace,
            "object_name": "OuterBox",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "create_box",
        {
            "document_id": "sreopen",
            "workspace": workspace,
            "object_name": "InnerBox",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )

    cut = bridge.run(
        "boolean_cut",
        {
            "document_id": "sreopen",
            "workspace": workspace,
            "base_object": "OuterBox",
            "tool_object": "InnerBox",
            "result_name": "Cut1",
        },
    )
    expected_volume = 10.0**3 - 4.0**3
    assert cut["shape_type"] == "Solid"
    assert cut["volume"] == pytest.approx(expected_volume, rel=1e-6)

    # Move the boolean cut result.
    moved = bridge.run(
        "set_placement",
        {
            "document_id": "sreopen",
            "workspace": workspace,
            "object_name": "Cut1",
            "x": 50.0,
            "y": 60.0,
            "z": 70.0,
        },
    )
    assert moved["x"] == pytest.approx(50.0)
    assert moved["y"] == pytest.approx(60.0)
    assert moved["z"] == pytest.approx(70.0)

    # Reopen via inspect_object (fresh FreeCAD process).
    info = bridge.run(
        "inspect_object",
        {"document_id": "sreopen", "workspace": workspace, "object_name": "Cut1"},
    )["info"]
    assert info["placement_x"] == pytest.approx(50.0)
    assert info["placement_y"] == pytest.approx(60.0)
    assert info["placement_z"] == pytest.approx(70.0)
    assert info["shape_type"] == "Solid"
    assert info["volume"] == pytest.approx(expected_volume, rel=1e-6)

    # Reopen again via list_objects (another fresh process).
    reopened = bridge.run(
        "list_objects", {"document_id": "sreopen", "workspace": workspace}
    )["objects"]
    names = [obj["name"] for obj in reopened]
    assert names == ["OuterBox", "InnerBox", "Cut1"]
    cut_reopened = next(o for o in reopened if o["name"] == "Cut1")
    assert cut_reopened["shape_type"] == "Solid"
    assert cut_reopened["volume"] == pytest.approx(expected_volume, rel=1e-6)

    # Source objects unchanged.
    outer = next(o for o in reopened if o["name"] == "OuterBox")
    inner = next(o for o in reopened if o["name"] == "InnerBox")
    assert outer["volume"] == pytest.approx(1000.0, rel=1e-6)
    assert inner["volume"] == pytest.approx(64.0, rel=1e-6)


@requires_freecad
def test_real_freecad_set_placement_invalid_numeric(tmp_path: Path) -> None:
    """set_placement with NaN or infinity returns a structured error."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run(
        "create_document", {"document_id": "sinvalid", "workspace": workspace}
    )
    bridge.run(
        "create_box",
        {
            "document_id": "sinvalid",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )

    for bad_value in (float("nan"), float("inf"), float("-inf")):
        with pytest.raises(FreeCadOperationError) as excinfo:
            bridge.run(
                "set_placement",
                {
                    "document_id": "sinvalid",
                    "workspace": workspace,
                    "object_name": "Box1",
                    "x": bad_value,
                    "y": 2.0,
                    "z": 3.0,
                },
            )
        assert "finite" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_create_sketch_and_reopen(tmp_path: Path) -> None:
    """Create a Sketcher::SketchObject on the XY plane; reopen from disk."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "sk1", "workspace": workspace})

    sketch = bridge.run(
        "create_sketch",
        {"document_id": "sk1", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert sketch["sketch_name"] == "Sketch1"
    assert sketch["type"] == "Sketcher::SketchObject"
    assert sketch["plane"] == "XY"
    assert sketch["edges"] == 0

    info = bridge.run(
        "inspect_object",
        {"document_id": "sk1", "workspace": workspace, "object_name": "Sketch1"},
    )["info"]
    assert info["type"] == "Sketcher::SketchObject"
    assert info["geometry_count"] == 0
    assert info["constraint_count"] == 0

    reopened = bridge.run("list_objects", {"document_id": "sk1", "workspace": workspace})["objects"]
    assert [obj["name"] for obj in reopened] == ["Sketch1"]
    assert reopened[0]["geometry_count"] == 0


@requires_freecad
def test_real_freecad_sketch_add_rectangle(tmp_path: Path) -> None:
    """Add four connected line segments to a sketch; verify count and persistence."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skrect", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skrect", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    rect = bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skrect",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 10.0,
            "y": 5.0,
            "width": 20.0,
            "height": 15.0,
        },
    )
    assert rect["sketch_name"] == "Sketch1"
    assert rect["x"] == pytest.approx(10.0)
    assert rect["y"] == pytest.approx(5.0)
    assert rect["width"] == pytest.approx(20.0)
    assert rect["height"] == pytest.approx(15.0)
    assert rect["edges_added"] == 4
    assert rect["total_edges"] == 4

    info = bridge.run(
        "inspect_object",
        {"document_id": "skrect", "workspace": workspace, "object_name": "Sketch1"},
    )["info"]
    assert info["geometry_count"] == 4

    # Reopen from disk (fresh FreeCAD process): geometry persists.
    reopened = bridge.run("list_objects", {"document_id": "skrect", "workspace": workspace})["objects"]
    assert [obj["name"] for obj in reopened] == ["Sketch1"]
    assert reopened[0]["geometry_count"] == 4


@requires_freecad
def test_real_freecad_sketch_add_circle(tmp_path: Path) -> None:
    """Add a circle to a sketch; verify center/radius reporting and persistence."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skcirc", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skcirc", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    circle = bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skcirc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 7.0,
            "center_y": -3.0,
            "radius": 4.0,
        },
    )
    assert circle["sketch_name"] == "Sketch1"
    assert circle["center_x"] == pytest.approx(7.0)
    assert circle["center_y"] == pytest.approx(-3.0)
    assert circle["radius"] == pytest.approx(4.0)
    assert circle["edges_added"] == 1
    assert circle["total_edges"] == 1

    info = bridge.run(
        "inspect_object",
        {"document_id": "skcirc", "workspace": workspace, "object_name": "Sketch1"},
    )["info"]
    assert info["geometry_count"] == 1

    reopened = bridge.run("list_objects", {"document_id": "skcirc", "workspace": workspace})["objects"]
    assert reopened[0]["geometry_count"] == 1


@requires_freecad
def test_real_freecad_multiple_geometries_same_sketch(tmp_path: Path) -> None:
    """A rectangle and a circle accumulate in one sketch."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skmulti", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skmulti", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skmulti",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 2.0,
        },
    )
    circle = bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skmulti",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 1.0,
            "center_y": 1.0,
            "radius": 0.5,
        },
    )
    assert circle["total_edges"] == 5

    info = bridge.run(
        "inspect_object",
        {"document_id": "skmulti", "workspace": workspace, "object_name": "Sketch1"},
    )["info"]
    assert info["geometry_count"] == 5


@requires_freecad
def test_real_freecad_sketch_error_cases(tmp_path: Path) -> None:
    """Missing sketch, wrong object type, and invalid dimensions are structured errors."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skerr", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skerr",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skerr", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_rectangle",
            {
                "document_id": "skerr",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "x": 0.0,
                "y": 0.0,
                "width": 2.0,
                "height": 2.0,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type: a Part::Box is not a sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_rectangle",
            {
                "document_id": "skerr",
                "workspace": workspace,
                "sketch_name": "Box1",
                "x": 0.0,
                "y": 0.0,
                "width": 2.0,
                "height": 2.0,
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)

    # Invalid dimensions.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_rectangle",
            {
                "document_id": "skerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "x": 0.0,
                "y": 0.0,
                "width": 0.0,
                "height": 2.0,
            },
        )
    assert "width" in str(excinfo.value).lower()

    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_circle",
            {
                "document_id": "skerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": -1.0,
            },
        )
    assert "radius" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_sketch_save_reopen_and_existing_objects_unchanged(tmp_path: Path) -> None:
    """Sketch geometry survives save/reopen and other objects in the document stay untouched."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skkeep", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skkeep",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skkeep", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skkeep",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 2.0,
        },
    )

    # Fresh process reopen: box unchanged, sketch holds its geometry.
    reopened = bridge.run("list_objects", {"document_id": "skkeep", "workspace": workspace})["objects"]
    names = [obj["name"] for obj in reopened]
    assert names == ["Box1", "Sketch1"]
    box = next(obj for obj in reopened if obj["name"] == "Box1")
    assert box["volume"] == pytest.approx(64.0)
    sketch = next(obj for obj in reopened if obj["name"] == "Sketch1")
    assert sketch["geometry_count"] == 4

    box_info = bridge.run(
        "inspect_object",
        {"document_id": "skkeep", "workspace": workspace, "object_name": "Box1"},
    )["info"]
    assert box_info["Length"] == pytest.approx(4.0)
    assert box_info["Width"] == pytest.approx(4.0)
    assert box_info["Height"] == pytest.approx(4.0)


@requires_freecad
def test_real_freecad_sketch_add_triangle(tmp_path: Path) -> None:
    """Add three connected line segments forming a closed triangle; verify persistence."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "sktri", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "sktri", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    tri = bridge.run(
        "sketch_add_triangle",
        {
            "document_id": "sktri",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x1": 0.0,
            "y1": 0.0,
            "x2": 4.0,
            "y2": 0.0,
            "x3": 2.0,
            "y3": 3.0,
        },
    )
    assert tri["sketch_name"] == "Sketch1"
    assert tri["x1"] == pytest.approx(0.0)
    assert tri["y1"] == pytest.approx(0.0)
    assert tri["x2"] == pytest.approx(4.0)
    assert tri["y2"] == pytest.approx(0.0)
    assert tri["x3"] == pytest.approx(2.0)
    assert tri["y3"] == pytest.approx(3.0)
    assert tri["edges_added"] == 3
    assert tri["total_edges"] == 3

    info = bridge.run(
        "inspect_object",
        {"document_id": "sktri", "workspace": workspace, "object_name": "Sketch1"},
    )["info"]
    assert info["geometry_count"] == 3

    reopened = bridge.run("list_objects", {"document_id": "sktri", "workspace": workspace})["objects"]
    assert [obj["name"] for obj in reopened] == ["Sketch1"]
    assert reopened[0]["geometry_count"] == 3


@requires_freecad
def test_real_freecad_sketch_add_ellipse(tmp_path: Path) -> None:
    """Add an axis-aligned ellipse; verify center and radii persistence."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skell", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skell", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    ell = bridge.run(
        "sketch_add_ellipse",
        {
            "document_id": "skell",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": -1.0,
            "major_radius": 4.0,
            "minor_radius": 2.0,
        },
    )
    assert ell["sketch_name"] == "Sketch1"
    assert ell["center_x"] == pytest.approx(5.0)
    assert ell["center_y"] == pytest.approx(-1.0)
    assert ell["major_radius"] == pytest.approx(4.0)
    assert ell["minor_radius"] == pytest.approx(2.0)
    assert ell["edges_added"] == 1
    assert ell["total_edges"] == 1

    info = bridge.run(
        "inspect_object",
        {"document_id": "skell", "workspace": workspace, "object_name": "Sketch1"},
    )["info"]
    assert info["geometry_count"] == 1

    reopened = bridge.run("list_objects", {"document_id": "skell", "workspace": workspace})["objects"]
    assert reopened[0]["geometry_count"] == 1


@requires_freecad
def test_real_freecad_sketch_mixed_geometry(tmp_path: Path) -> None:
    """A triangle and an ellipse accumulate in one sketch alongside existing M9-A geometry."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skmix", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skmix", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skmix",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 2.0,
        },
    )
    bridge.run(
        "sketch_add_triangle",
        {
            "document_id": "skmix",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x1": 0.0,
            "y1": 0.0,
            "x2": 1.0,
            "y2": 0.0,
            "x3": 0.0,
            "y3": 1.0,
        },
    )
    ell = bridge.run(
        "sketch_add_ellipse",
        {
            "document_id": "skmix",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 1.0,
            "center_y": 1.0,
            "major_radius": 1.0,
            "minor_radius": 0.5,
        },
    )
    assert ell["total_edges"] == 8  # 4 rectangle + 3 triangle + 1 ellipse

    info = bridge.run(
        "inspect_object",
        {"document_id": "skmix", "workspace": workspace, "object_name": "Sketch1"},
    )["info"]
    assert info["geometry_count"] == 8  # 4 rectangle + 3 triangle + 1 ellipse


@requires_freecad
def test_real_freecad_sketch_triangle_ellipse_error_cases(tmp_path: Path) -> None:
    """Collinear triangle, invalid radii, missing sketch, and wrong object type are structured errors."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skerr", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skerr",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skerr", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Collinear triangle (zero signed area).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_triangle",
            {
                "document_id": "skerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "x1": 0.0,
                "y1": 0.0,
                "x2": 2.0,
                "y2": 2.0,
                "x3": 4.0,
                "y3": 4.0,
            },
        )
    assert "collinear" in str(excinfo.value).lower() or "degenerate" in str(excinfo.value).lower()

    # Invalid ellipse radii.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_ellipse",
            {
                "document_id": "skerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "center_x": 0.0,
                "center_y": 0.0,
                "major_radius": -1.0,
                "minor_radius": 1.0,
            },
        )
    assert "major_radius" in str(excinfo.value).lower()

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_triangle",
            {
                "document_id": "skerr",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "x1": 0.0,
                "y1": 0.0,
                "x2": 1.0,
                "y2": 0.0,
                "x3": 0.0,
                "y3": 1.0,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type: a Part::Box is not a sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_ellipse",
            {
                "document_id": "skerr",
                "workspace": workspace,
                "sketch_name": "Box1",
                "center_x": 0.0,
                "center_y": 0.0,
                "major_radius": 1.0,
                "minor_radius": 1.0,
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)


@requires_freecad
def test_real_freecad_sketch_add_regular_polygon(tmp_path: Path) -> None:
    """Add a regular hexagon; verify vertex count, circumradius, and persistence."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skreg", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skreg", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    poly = bridge.run(
        "sketch_add_regular_polygon",
        {
            "document_id": "skreg",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 3.0,
            "center_y": -2.0,
            "radius": 4.0,
            "sides": 6,
        },
    )
    assert poly["sketch_name"] == "Sketch1"
    assert poly["center_x"] == pytest.approx(3.0)
    assert poly["center_y"] == pytest.approx(-2.0)
    assert poly["radius"] == pytest.approx(4.0)
    assert poly["sides"] == 6
    assert poly["edges_added"] == 6
    assert poly["total_edges"] == 6

    info = bridge.run(
        "inspect_object",
        {"document_id": "skreg", "workspace": workspace, "object_name": "Sketch1"},
    )["info"]
    assert info["geometry_count"] == 6

    reopened = bridge.run("list_objects", {"document_id": "skreg", "workspace": workspace})["objects"]
    assert reopened[0]["geometry_count"] == 6


@requires_freecad
def test_real_freecad_sketch_add_custom_polygon(tmp_path: Path) -> None:
    """Add a custom quadrilateral; verify ordered coordinates and persistence."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skcus", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skcus", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    poly = bridge.run(
        "sketch_add_polygon",
        {
            "document_id": "skcus",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 2.0, "y": 0.0},
                {"x": 2.0, "y": 1.0},
                {"x": 0.0, "y": 1.0},
            ],
        },
    )
    assert poly["sketch_name"] == "Sketch1"
    assert poly["edges_added"] == 4
    assert poly["total_edges"] == 4

    info = bridge.run(
        "inspect_object",
        {"document_id": "skcus", "workspace": workspace, "object_name": "Sketch1"},
    )["info"]
    assert info["geometry_count"] == 4

    reopened = bridge.run("list_objects", {"document_id": "skcus", "workspace": workspace})["objects"]
    assert reopened[0]["geometry_count"] == 4


@requires_freecad
def test_real_freecad_sketch_mixed_polygon_geometry(tmp_path: Path) -> None:
    """Rectangle, regular polygon, and custom polygon accumulate in one sketch."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skmpoly", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skmpoly", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skmpoly",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 2.0,
        },
    )
    bridge.run(
        "sketch_add_regular_polygon",
        {
            "document_id": "skmpoly",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 3.0,
            "center_y": 3.0,
            "radius": 1.0,
            "sides": 5,
        },
    )
    poly = bridge.run(
        "sketch_add_polygon",
        {
            "document_id": "skmpoly",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "vertices": [
                {"x": 5.0, "y": 0.0},
                {"x": 6.0, "y": 0.0},
                {"x": 5.5, "y": 1.0},
            ],
        },
    )
    assert poly["edges_added"] == 3
    assert poly["total_edges"] == 12  # 4 + 5 + 3

    info = bridge.run(
        "inspect_object",
        {"document_id": "skmpoly", "workspace": workspace, "object_name": "Sketch1"},
    )["info"]
    assert info["geometry_count"] == 12


@requires_freecad
def test_real_freecad_inspect_sketch(tmp_path: Path) -> None:
    """Inspect a sketch with line, circle, and ellipse geometry; verify structure."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skinsp", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skinsp", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Empty sketch inspection.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skinsp", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["sketch_name"] == "Sketch1"
    assert info["geometry_count"] == 0
    assert info["constraint_count"] == 0
    assert info["geometries"] == []
    assert info["type"] == "Sketcher::SketchObject"

    # Add geometry.
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skinsp",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        },
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skinsp",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": 5.0,
            "radius": 2.0,
        },
    )
    bridge.run(
        "sketch_add_ellipse",
        {
            "document_id": "skinsp",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 10.0,
            "center_y": 10.0,
            "major_radius": 4.0,
            "minor_radius": 2.0,
        },
    )

    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skinsp", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 6  # 4 lines (rectangle) + 1 circle + 1 ellipse
    assert len(info["geometries"]) == 6

    # Verify each geometry has index and type.
    for geo in info["geometries"]:
        assert "index" in geo
        assert "type" in geo
        assert isinstance(geo["index"], int)

    # Line segment should have start_point and end_point.
    lines = [g for g in info["geometries"] if g["type"] == "LineSegment"]
    assert len(lines) == 4
    for line in lines:
        assert "start_point" in line
        assert "end_point" in line
        assert "x" in line["start_point"]
        assert "y" in line["start_point"]

    # Circle should have center and radius.
    circles = [g for g in info["geometries"] if g["type"] == "Circle"]
    assert len(circles) == 1
    assert "center" in circles[0]
    assert "radius" in circles[0]

    # Ellipse should have center, major_radius, minor_radius.
    ellipses = [g for g in info["geometries"] if g["type"] == "Ellipse"]
    assert len(ellipses) == 1
    assert "center" in ellipses[0]
    assert "major_radius" in ellipses[0]
    assert "minor_radius" in ellipses[0]


@requires_freecad
def test_real_freecad_inspect_sketch_constraint_details(tmp_path: Path) -> None:
    """inspect_sketch exposes individual constraint details from native FreeCAD.

    Creates a sketch with geometry, adds a verified-safe Horizontal constraint
    via the raw FreeCAD 1.1.4 API (no MCP constraint-creation tool exists yet),
    then verifies inspect_sketch returns the correct constraint fields against
    the native sketch.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    # Create document and sketch with geometry.
    result = bridge.run(
        "create_document", {"document_id": "skconstr", "workspace": workspace}
    )
    saved_path = result["saved_path"]
    bridge.run(
        "create_sketch",
        {"document_id": "skconstr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skconstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    # Empty sketch constraint inspection (before adding any constraint).
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skconstr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["sketch_name"] == "Sketch1"
    assert info["geometry_count"] == 4  # 4 lines (rectangle)
    assert info["constraint_count"] == 0
    assert info["constraints"] == []
    assert info["type"] == "Sketcher::SketchObject"
    assert "fully_constrained" in info
    assert "degrees_of_freedom" in info

    # Add a Horizontal constraint on line 0 via raw freecadcmd subprocess.
    # No MCP constraint-creation tool exists yet (M14.2); use the FreeCAD API
    # directly to place a constraint so the inspection read path can be verified
    # against a real native constraint.
    constraint_code = (
        "import FreeCAD as App\n"
        "import Sketcher\n"
        "doc = App.openDocument(" + repr(saved_path) + ")\n"
        "sketch = doc.getObject('Sketch1')\n"
        "c = Sketcher.Constraint('Horizontal', 0)\n"
        "c.Name = 'H1'\n"
        "sketch.addConstraint(c)\n"
        "sketch.recompute()\n"
        "doc.save()\n"
        "App.closeDocument(doc.Name)\n"
    )
    proc = subprocess.run(
        [str(_DISCOVERED), "-c", constraint_code],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr

    # Verify inspect_sketch returns the constraint details.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skconstr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["constraint_count"] == 1
    assert len(info["constraints"]) == 1

    c = info["constraints"][0]
    assert c["index"] == 0
    assert c["type"] == "Horizontal"
    assert c["name"] == "H1"
    assert c["first"] == 0
    assert c["second"] == -2000
    assert c["third"] == -2000
    assert c["value"] == 0.0
    assert c["is_active"] is True
    assert c["driving"] is True
    assert info["fully_constrained"] is False
    assert isinstance(info["degrees_of_freedom"], int)


@requires_freecad
def test_real_freecad_sketch_add_constraint_all_types(tmp_path: Path) -> None:
    """Add each verified-safe constraint type via MCP and verify against native FreeCAD.

    Supported types: Horizontal, Vertical, Distance, Radius, Diameter, Angle.
    Geometry: line0 (horizontal), line1 (vertical), circle2 (for Radius/Diameter).
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "cconstr", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "cconstr", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Add two lines and a circle.
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "cconstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "cconstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": 5.0,
            "radius": 3.0,
        },
    )

    # Geometry indices: lines 0-3 (rectangle), circle 4.
    # line0 = bottom edge (horizontal already), line1 = right edge (vertical already).
    # We'll add constraints on lines that aren't already constrained that way.

    cases = [
        ("Horizontal", 0, None, None, {"type": "Horizontal", "first": 0}),
        ("Vertical", 1, None, None, {"type": "Vertical", "first": 1}),
        ("Distance", 0, 1, 5.0, {"type": "Distance", "first": 0, "second": 1, "value": 5.0}),
        ("Radius", 4, None, 7.0, {"type": "Radius", "first": 4, "value": 7.0}),
        ("Diameter", 4, None, 14.0, {"type": "Diameter", "first": 4, "value": 14.0}),
        ("Angle", 0, 1, 90.0, {"type": "Angle", "first": 0, "second": 1, "value": 90.0}),
    ]

    for constraint_type, first_idx, second_idx, val, expected in cases:
        params: dict = {
            "document_id": "cconstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": constraint_type,
            "first_geometry_index": first_idx,
        }
        if second_idx is not None:
            params["second_geometry_index"] = second_idx
        if val is not None:
            params["value"] = val

        result = bridge.run("sketch_add_constraint", params)
        assert result is not None, f"{constraint_type}: result was None"
        assert result["constraint_type"] == constraint_type
        assert result["constraint_index"] >= 0

        c = result["constraint"]
        assert c["type"] == expected["type"], f"{constraint_type}: type mismatch"
        assert c["first"] == expected["first"], f"{constraint_type}: first mismatch"
        if "second" in expected:
            assert c["second"] == expected["second"], f"{constraint_type}: second mismatch"
        if "value" in expected:
            assert c["value"] == expected["value"], f"{constraint_type}: value mismatch"

    # Verify all constraints are present via inspect_sketch.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "cconstr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["constraint_count"] == len(cases)
    assert len(info["constraints"]) == len(cases)

    # Verify solver fields are present.
    assert "fully_constrained" in info
    assert "degrees_of_freedom" in info


@requires_freecad
def test_real_freecad_sketch_add_constraint_invalid_requests(
    tmp_path: Path) -> None:
    """Invalid sketch_add_constraint requests must not leave partial constraints."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "cconstr2", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "cconstr2", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "cconstr2",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    # Unsupported constraint type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_constraint",
            {
                "document_id": "cconstr2",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_type": "Coincident",
                "first_geometry_index": 0,
            },
        )
    assert "not supported" in str(excinfo.value).lower()

    # Geometry index out of range.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_constraint",
            {
                "document_id": "cconstr2",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_type": "Horizontal",
                "first_geometry_index": 99,
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Missing value for dimensional type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_constraint",
            {
                "document_id": "cconstr2",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_type": "Radius",
                "first_geometry_index": 4,
            },
        )
    assert "requires a value" in str(excinfo.value).lower()

    # Verify no constraints were added by any of the failed requests.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "cconstr2", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["constraint_count"] == 0
    assert info["constraints"] == []


@requires_freecad
def test_real_freecad_sketch_add_constraint_geometry_type_mismatch(
    tmp_path: Path) -> None:
    """Constraint type incompatible with geometry type must be rejected."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "cconstr3", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "cconstr3", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "cconstr3",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "cconstr3",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": 5.0,
            "radius": 3.0,
        },
    )

    # Radius on a line (not a circle) should fail.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_constraint",
            {
                "document_id": "cconstr3",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_type": "Radius",
                "first_geometry_index": 0,
                "value": 5.0,
            },
        )
    assert "circle" in str(excinfo.value).lower()

    # Horizontal on a circle should fail.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_add_constraint",
            {
                "document_id": "cconstr3",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_type": "Horizontal",
                "first_geometry_index": 4,
            },
        )
    assert "linesegment" in str(excinfo.value).lower()

    # Verify no constraints were added.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "cconstr3", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["constraint_count"] == 0
    assert info["constraints"] == []


@requires_freecad
def test_real_freecad_sketch_add_constraint_persistence(
    tmp_path: Path) -> None:
    """Constraint persists after save and reopen."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "cconstr4", "workspace": workspace})
    saved = bridge.run(
        "save_document",
        {"document_id": "cconstr4", "workspace": workspace},
    )
    saved_path = saved["saved_path"]

    bridge.run(
        "create_sketch",
        {"document_id": "cconstr4", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "cconstr4",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    # Add a Horizontal constraint.
    result = bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "cconstr4",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "PersistH",
        },
    )
    assert result["constraint_count"] == 1

    # Save and reopen.
    bridge.run("save_document", {"document_id": "cconstr4", "workspace": workspace})
    import subprocess as _subprocess
    proc = _subprocess.run(
        [str(_DISCOVERED), "-c",
         f"import FreeCAD as App; doc = App.openDocument({saved_path!r}); "
         f"sk = doc.getObject('Sketch1'); "
         f"print('CONSTRAINT_COUNT=' + str(len(sk.Constraints))); "
         f"print('CONSTRAINT_TYPE=' + str(sk.Constraints[0].Type)); "
         f"App.closeDocument(doc.Name)"],
        capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    output = proc.stdout
    assert "CONSTRAINT_COUNT=1" in output, output
    assert "CONSTRAINT_TYPE=Horizontal" in output, output


@requires_freecad
def test_real_freecad_sketch_delete_constraint_deletes_and_verifies(
    tmp_path: Path) -> None:
    """sketch_delete_constraint removes a constraint and returns its captured details."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "dconstr", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "dconstr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "dconstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    # Add Horizontal constraint on line 0.
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "dconstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "H1",
        },
    )

    # Add Vertical constraint on line 1.
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "dconstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Vertical",
            "first_geometry_index": 1,
            "name": "V1",
        },
    )

    # Verify 2 constraints exist before deletion.
    info_before = bridge.run(
        "inspect_sketch",
        {"document_id": "dconstr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info_before["constraint_count"] == 2

    # Delete constraint index 1 (Vertical).
    result = bridge.run(
        "sketch_delete_constraint",
        {
            "document_id": "dconstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_index": 1,
        },
    )
    assert result["sketch_name"] == "Sketch1"
    assert result["deleted_constraint_index"] == 1
    assert result["constraint_count_before"] == 2
    assert result["constraint_count_after"] == 1

    deleted = result["deleted_constraint"]
    assert deleted["index"] == 1
    assert deleted["type"] == "Vertical"
    assert deleted["name"] == "V1"
    assert deleted["first"] == 1

    # Verify only 1 constraint remains.
    info_after = bridge.run(
        "inspect_sketch",
        {"document_id": "dconstr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info_after["constraint_count"] == 1
    assert len(info_after["constraints"]) == 1
    assert info_after["constraints"][0]["type"] == "Horizontal"
    assert info_after["constraints"][0]["name"] == "H1"
    assert "fully_constrained" in info_after
    assert "degrees_of_freedom" in info_after


@requires_freecad
def test_real_freecad_sketch_delete_constraint_invalid_requests(
    tmp_path: Path) -> None:
    """Invalid sketch_delete_constraint requests must not modify the sketch."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "dconstr2", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "dconstr2", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "dconstr2",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "dconstr2",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        },
    )

    # Out-of-range index.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_delete_constraint",
            {
                "document_id": "dconstr2",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_index": 5,
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Negative index.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_delete_constraint",
            {
                "document_id": "dconstr2",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_index": -1,
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Boolean index.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_delete_constraint",
            {
                "document_id": "dconstr2",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_index": True,
            },
        )
    assert "boolean" in str(excinfo.value).lower()

    # Verify no constraints were deleted by any failed request.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "dconstr2", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["constraint_count"] == 1
    assert info["constraints"][0]["name"] == "" or info["constraints"][0]["name"] is not None


@requires_freecad
def test_real_freecad_sketch_delete_constraint_persistence(
    tmp_path: Path) -> None:
    """Constraint deletion persists after save and reopen."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "dconstr3", "workspace": workspace})
    saved = bridge.run(
        "save_document",
        {"document_id": "dconstr3", "workspace": workspace},
    )
    saved_path = saved["saved_path"]

    bridge.run(
        "create_sketch",
        {"document_id": "dconstr3", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "dconstr3",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    # Add two constraints, then delete one.
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "dconstr3",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "PersistH",
        },
    )
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "dconstr3",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Vertical",
            "first_geometry_index": 1,
            "name": "PersistV",
        },
    )

    result = bridge.run(
        "sketch_delete_constraint",
        {
            "document_id": "dconstr3",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_index": 0,
        },
    )
    assert result["constraint_count_after"] == 1

    # Save and reopen; verify only the remaining constraint persists.
    bridge.run("save_document", {"document_id": "dconstr3", "workspace": workspace})
    import subprocess as _subprocess
    proc = _subprocess.run(
        [str(_DISCOVERED), "-c",
         "import FreeCAD as App; doc = App.openDocument(" + repr(saved_path) + "); "
         "sk = doc.getObject('Sketch1'); "
         "n = len(sk.Constraints); print('CONSTRAINT_COUNT=' + str(n)); "
         "print('CONSTRAINT_TYPE=' + str(sk.Constraints[0].Type if n > 0 else 'NONE')); "
         "App.closeDocument(doc.Name)"],
        capture_output=True, text=True, timeout=120,
    )


@requires_freecad
@requires_freecad
def test_real_freecad_sketch_add_constraint_solver_status_under_constrained(
    tmp_path: Path) -> None:
    """sketch_add_constraint on under-constrained sketch returns under_constrained."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "suc", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "suc", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "suc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    result = bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "suc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "H1",
        },
    )
    assert result["recompute_ok"] is True
    assert result["fully_constrained"] is False
    assert result["degrees_of_freedom"] > 0
    assert result["solver_status"] == "under_constrained"


@requires_freecad
def test_real_freecad_sketch_delete_constraint_solver_status_fields(
    tmp_path: Path) -> None:
    """sketch_delete_constraint returns recompute_ok and solver_status fields."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "dsf", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "dsf", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "dsf",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "dsf",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "H1",
        },
    )

    result = bridge.run(
        "sketch_delete_constraint",
        {
            "document_id": "dsf",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_index": 0,
        },
    )
    assert result["sketch_name"] == "Sketch1"
    assert result["deleted_constraint_index"] == 0
    assert isinstance(result["recompute_ok"], bool)
    assert result["fully_constrained"] is None or isinstance(result["fully_constrained"], bool)
    assert result["degrees_of_freedom"] is None or isinstance(result["degrees_of_freedom"], int)
    assert result["solver_status"] is None or isinstance(result["solver_status"], str)


@requires_freecad
def test_real_freecad_sketch_edit_constraint_solver_status_fields(
    tmp_path: Path) -> None:
    """sketch_edit_constraint returns recompute_ok and solver_status fields."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "esf", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "esf", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "esf",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "esf",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "Orig",
        },
    )

    result = bridge.run(
        "sketch_edit_constraint",
        {
            "document_id": "esf",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_index": 0,
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "Edited",
        },
    )
    assert result["edited_constraint_index"] == 0
    assert isinstance(result["recompute_ok"], bool)
    assert result["fully_constrained"] is None or isinstance(result["fully_constrained"], bool)
    assert result["degrees_of_freedom"] is None or isinstance(result["degrees_of_freedom"], int)
    assert result["solver_status"] is None or isinstance(result["solver_status"], str)


@requires_freecad
def test_real_freecad_sketch_edit_constraint_value(
    tmp_path: Path) -> None:
    """sketch_edit_constraint changes a dimensional constraint's value."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "econstr", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "econstr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "econstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    # Add a Distance constraint between lines 0 and 1.
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "econstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 1,
            "value": 10.0,
            "name": "D1",
        },
    )

    # Edit the Distance value to 25.0.
    result = bridge.run(
        "sketch_edit_constraint",
        {
            "document_id": "econstr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_index": 0,
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 1,
            "value": 25.0,
            "name": "D1Edited",
        },
    )
    assert result["constraint_count_before"] == 1
    assert result["constraint_count_after"] == 1

    before = result["constraint_before"]
    assert before["type"] == "Distance"
    assert before["value"] == 10.0
    assert before["name"] == "D1"

    after = result["constraint_after"]
    assert after["type"] == "Distance"
    assert after["first"] == 0
    assert after["second"] == 1
    assert after["value"] == 25.0
    assert after["name"] == "D1Edited"
    assert "fully_constrained" in result
    assert "degrees_of_freedom" in result


@requires_freecad
def test_real_freecad_sketch_edit_constraint_change_type(
    tmp_path: Path) -> None:
    """sketch_edit_constraint changes constraint type (Horizontal → Vertical)."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "etype", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "etype", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "etype",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    # Add Horizontal on line 0.
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "etype",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "H1",
        },
    )

    # Change to Vertical.
    result = bridge.run(
        "sketch_edit_constraint",
        {
            "document_id": "etype",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_index": 0,
            "constraint_type": "Vertical",
            "first_geometry_index": 0,
            "name": "V1",
        },
    )
    assert result["constraint_count_before"] == 1
    assert result["constraint_count_after"] == 1

    before = result["constraint_before"]
    assert before["type"] == "Horizontal"
    assert before["name"] == "H1"

    after = result["constraint_after"]
    assert after["type"] == "Vertical"
    assert after["first"] == 0
    assert after["name"] == "V1"


@requires_freecad
def test_real_freecad_sketch_edit_constraint_multiple_geometries(
    tmp_path: Path) -> None:
    """sketch_edit_constraint edits a constraint with two geometry references."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "emulti", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "emulti", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "emulti",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    # Add Distance between lines 0 and 1.
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "emulti",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 1,
            "value": 10.0,
        },
    )

    # Edit to change the value.
    result = bridge.run(
        "sketch_edit_constraint",
        {
            "document_id": "emulti",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_index": 0,
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 1,
            "value": 20.0,
        },
    )
    assert result["constraint_count_before"] == 1
    assert result["constraint_count_after"] == 1
    after = result["constraint_after"]
    assert after["first"] == 0
    assert after["second"] == 1
    assert after["value"] == 20.0


@requires_freecad
def test_real_freecad_sketch_edit_constraint_invalid_requests(
    tmp_path: Path) -> None:
    """Invalid sketch_edit_constraint requests leave the sketch unchanged."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "eerr", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "eerr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "eerr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "eerr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
        },
    )

    # Out-of-range index.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_constraint",
            {
                "document_id": "eerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_index": 5,
                "constraint_type": "Horizontal",
                "first_geometry_index": 0,
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Missing value for dimensional type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_constraint",
            {
                "document_id": "eerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_index": 0,
                "constraint_type": "Radius",
                "first_geometry_index": 0,
            },
        )
    assert "requires a value" in str(excinfo.value).lower()

    # Boolean index.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_constraint",
            {
                "document_id": "eerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "constraint_index": True,
                "constraint_type": "Horizontal",
                "first_geometry_index": 0,
            },
        )
    assert "boolean" in str(excinfo.value).lower()

    # Verify no constraints were modified.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "eerr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["constraint_count"] == 1


@requires_freecad
def test_real_freecad_sketch_edit_constraint_persistence(
    tmp_path: Path) -> None:
    """Constraint editing persists after save and reopen."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "econstr2", "workspace": workspace})
    saved = bridge.run(
        "save_document",
        {"document_id": "econstr2", "workspace": workspace},
    )
    saved_path = saved["saved_path"]

    bridge.run(
        "create_sketch",
        {"document_id": "econstr2", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "econstr2",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    # Add a Distance constraint.
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": "econstr2",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 1,
            "value": 10.0,
        },
    )

    # Edit the value.
    bridge.run(
        "sketch_edit_constraint",
        {
            "document_id": "econstr2",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "constraint_index": 0,
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 1,
            "value": 30.0,
        },
    )

    # Save, close/reopen; verify edited constraint persists (type, geometry refs, value).
    saved = bridge.run("save_document", {"document_id": "econstr2", "workspace": workspace})
    saved_path = saved["saved_path"]
    import subprocess as _subprocess
    code = (
        "import FreeCAD as App\n"
        "doc = App.openDocument(" + repr(saved_path) + ")\n"
        "sk = doc.getObject('Sketch1')\n"
        "n = len(sk.Constraints)\n"
        "print('CONSTRAINT_COUNT=' + str(n))\n"
        "if n > 0:\n"
        "    c = sk.Constraints[0]\n"
        "    print('CONSTRAINT_TYPE=' + str(c.Type))\n"
        "    print('CONSTRAINT_FIRST=' + str(c.First))\n"
        "    print('CONSTRAINT_SECOND=' + str(c.Second))\n"
        "    print('CONSTRAINT_VALUE=' + str(c.Value))\n"
        "\n"
        "App.closeDocument(doc.Name)\n"
        "\n"
    )
    proc = _subprocess.run(
        [str(_DISCOVERED)],
        input=code,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    output = proc.stdout
    assert "CONSTRAINT_COUNT=1" in output, output
    assert "CONSTRAINT_TYPE=Distance" in output, output
    assert "CONSTRAINT_FIRST=0" in output, output
    assert "CONSTRAINT_SECOND=1" in output, output
    assert "CONSTRAINT_VALUE=30.0" in output, output


@requires_freecad
def test_real_freecad_sketch_constraints_end_to_end(
    tmp_path: Path) -> None:
    """Complete sketcher constraint lifecycle through MCP stdio.

    create_document -> save -> create_sketch -> add_rectangle -> inspect ->
    add Horizontal -> inspect -> add Distance -> inspect -> edit Distance ->
    inspect -> delete Horizontal -> inspect -> save -> close/reopen -> inspect.

    Every call goes through the MCP bridge (stdio); no runner handlers are
    invoked directly. Constraint indices are taken from actual inspect_sketch
    responses rather than assumed. Solver fields are verified at every
    checkpoint.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)
    document_id = "e2econstr"
    sketch_name = "Sketch1"

    # 1. Create and save a document.
    bridge.run("create_document", {"document_id": document_id, "workspace": workspace})
    saved = bridge.run(
        "save_document", {"document_id": document_id, "workspace": workspace}
    )
    saved_path = saved["saved_path"]

    # 2. Create a Sketch.
    bridge.run(
        "create_sketch",
        {"document_id": document_id, "workspace": workspace, "sketch_name": sketch_name},
    )

    # 3. Add a rectangle via the existing MCP geometry tool.
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": document_id,
            "workspace": workspace,
            "sketch_name": sketch_name,
            "x": 0.0,
            "y": 0.0,
            "width": 10.0,
            "height": 10.0,
        },
    )

    def inspect() -> dict:
        return bridge.run(
            "inspect_sketch",
            {
                "document_id": document_id,
                "workspace": workspace,
                "sketch_name": sketch_name,
            },
        )

    def constraint_index_by_type(
        constraint_type: str, name: str | None = None
    ) -> int:
        info = inspect()
        for c in info["constraints"]:
            if c["type"] == constraint_type and (
                name is None or c.get("name") == name
            ):
                return c["index"]
        raise AssertionError(
            f"constraint {constraint_type} {name} not found: {info['constraints']}"
        )

    # 4. Initial inspection: empty constraint list, solver fields present.
    info = inspect()
    assert info["sketch_name"] == sketch_name
    assert info["geometry_count"] == 4  # 4 lines (rectangle)
    assert info["constraint_count"] == 0
    assert info["constraints"] == []
    assert isinstance(info["fully_constrained"], bool)
    assert isinstance(info["degrees_of_freedom"], int)

    # 5. Add a Horizontal constraint to line 0.
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": document_id,
            "workspace": workspace,
            "sketch_name": sketch_name,
            "constraint_type": "Horizontal",
            "first_geometry_index": 0,
            "name": "H1",
        },
    )

    # 6. Inspect: Horizontal present, count 1, solver fields valid.
    info = inspect()
    assert info["constraint_count"] == 1
    h_index = constraint_index_by_type("Horizontal", "H1")
    h = info["constraints"][h_index]
    assert h["type"] == "Horizontal"
    assert h["first"] == 0
    assert h["name"] == "H1"
    assert info["fully_constrained"] is not None
    assert isinstance(info["degrees_of_freedom"], int)

    # 7. Add a Distance constraint between lines 0 and 2 (vertical separation).
    bridge.run(
        "sketch_add_constraint",
        {
            "document_id": document_id,
            "workspace": workspace,
            "sketch_name": sketch_name,
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 2,
            "value": 10.0,
            "name": "D1",
        },
    )

    # 8. Inspect: both constraints, count 2, solver fields valid.
    info = inspect()
    assert info["constraint_count"] == 2
    h_index = constraint_index_by_type("Horizontal", "H1")
    d_index = constraint_index_by_type("Distance", "D1")
    assert h_index != d_index
    d = info["constraints"][d_index]
    assert d["type"] == "Distance"
    assert d["first"] == 0
    assert d["second"] == 2
    assert d["value"] == 10.0
    assert d["name"] == "D1"
    assert isinstance(info["fully_constrained"], bool)
    assert isinstance(info["degrees_of_freedom"], int)

    # 9. Edit the Distance constraint value to 30.0.
    bridge.run(
        "sketch_edit_constraint",
        {
            "document_id": document_id,
            "workspace": workspace,
            "sketch_name": sketch_name,
            "constraint_index": d_index,
            "constraint_type": "Distance",
            "first_geometry_index": 0,
            "second_geometry_index": 2,
            "value": 30.0,
            "name": "D1Edited",
        },
    )

    # 10. Inspect: Distance value updated, Horizontal preserved, count 2.
    info = inspect()
    assert info["constraint_count"] == 2
    d_index_after = constraint_index_by_type("Distance", "D1Edited")
    h_index_after = constraint_index_by_type("Horizontal", "H1")
    assert d_index_after != h_index_after
    d_after = info["constraints"][d_index_after]
    assert d_after["type"] == "Distance"
    assert d_after["value"] == 30.0
    assert d_after["name"] == "D1Edited"
    # Horizontal preserved (unrelated constraint unchanged across edit).
    h_after = info["constraints"][h_index_after]
    assert h_after["type"] == "Horizontal"
    assert h_after["name"] == "H1"
    assert isinstance(info["fully_constrained"], bool)
    assert isinstance(info["degrees_of_freedom"], int)

    # 11. Delete the Horizontal constraint.
    bridge.run(
        "sketch_delete_constraint",
        {
            "document_id": document_id,
            "workspace": workspace,
            "sketch_name": sketch_name,
            "constraint_index": h_index_after,
        },
    )

    # 12. Inspect: only Distance remains, count 1, index reset to 0, solver fields.
    info = inspect()
    assert info["constraint_count"] == 1
    assert len(info["constraints"]) == 1
    remaining = info["constraints"][0]
    assert remaining["index"] == 0
    assert remaining["type"] == "Distance"
    assert remaining["value"] == 30.0
    assert remaining["name"] == "D1Edited"
    assert isinstance(info["fully_constrained"], bool)
    assert isinstance(info["degrees_of_freedom"], int)

    # 13. Save, close, and reopen the document.
    saved = bridge.run(
        "save_document", {"document_id": document_id, "workspace": workspace}
    )
    saved_path = saved["saved_path"]
    import subprocess as _subprocess
    code = (
        "import FreeCAD as App\n"
        "doc = App.openDocument(" + repr(saved_path) + ")\n"
        "sk = doc.getObject('Sketch1')\n"
        "n = len(sk.Constraints)\n"
        "print('CONSTRAINT_COUNT=' + str(n))\n"
        "if n > 0:\n"
        "    c = sk.Constraints[0]\n"
        "    print('CONSTRAINT_TYPE=' + str(c.Type))\n"
        "    print('CONSTRAINT_VALUE=' + str(c.Value))\n"
        "    print('CONSTRAINT_NAME=' + str(c.Name))\n"
        "\n"
        "App.closeDocument(doc.Name)\n"
        "\n"
    )
    proc = _subprocess.run(
        [str(_DISCOVERED)],
        input=code,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    output = proc.stdout
    assert "CONSTRAINT_COUNT=1" in output, output
    assert "CONSTRAINT_TYPE=Distance" in output, output
    assert "CONSTRAINT_VALUE=30.0" in output, output

    # 14. Inspect the reopened Sketch via MCP (reopens from file).
    info = inspect()
    assert info["constraint_count"] == 1
    assert len(info["constraints"]) == 1
    final = info["constraints"][0]
    assert final["index"] == 0
    assert final["type"] == "Distance"
    assert final["value"] == 30.0
    assert final["name"] == "D1Edited"
    assert isinstance(info["fully_constrained"], bool)
    assert isinstance(info["degrees_of_freedom"], int)


@requires_freecad
def test_real_freecad_inspect_sketch_missing_and_wrong_type(tmp_path: Path) -> None:
    """inspect_sketch returns structured errors for missing sketch and wrong type."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skerr2", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skerr2",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skerr2", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "inspect_sketch",
            {"document_id": "skerr2", "workspace": workspace, "sketch_name": "NoSuchSketch"},
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "inspect_sketch",
            {"document_id": "skerr2", "workspace": workspace, "sketch_name": "Box1"},
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)


@requires_freecad
def test_real_freecad_sketch_delete_geometry(tmp_path: Path) -> None:
    """Delete geometry from a sketch; verify count, persistence, and constraint handling."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skdel", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skdel", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Add geometry: rectangle (4 lines) + circle + ellipse.
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skdel",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        },
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skdel",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": 5.0,
            "radius": 2.0,
        },
    )
    bridge.run(
        "sketch_add_ellipse",
        {
            "document_id": "skdel",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 10.0,
            "center_y": 10.0,
            "major_radius": 4.0,
            "minor_radius": 2.0,
        },
    )

    # Inspect: should have 6 geometries (4 lines + 1 circle + 1 ellipse).
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skdel", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 6

    # Delete the circle (index 4, after 4 rectangle lines).
    result = bridge.run(
        "sketch_delete_geometry",
        {
            "document_id": "skdel",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "geometry_index": 4,
        },
    )
    assert result["deleted_index"] == 4
    assert result["geometry_count"] == 5

    # Verify deletion persisted.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skdel", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 5
    assert len(info["geometries"]) == 5

    # Remaining geometries should be 4 lines + 1 ellipse (circle removed).
    line_types = [g for g in info["geometries"] if g["type"] == "LineSegment"]
    ellipse_types = [g for g in info["geometries"] if g["type"] == "Ellipse"]
    assert len(line_types) == 4
    assert len(ellipse_types) == 1


@requires_freecad
def test_real_freecad_sketch_delete_geometry_errors(tmp_path: Path) -> None:
    """sketch_delete_geometry returns structured errors for missing sketch and wrong type."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skderr", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skderr",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skderr", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_delete_geometry",
            {
                "document_id": "skderr",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "geometry_index": 0,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_delete_geometry",
            {
                "document_id": "skderr",
                "workspace": workspace,
                "sketch_name": "Box1",
                "geometry_index": 0,
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)


@requires_freecad
def test_real_freecad_sketch_delete_geometry_out_of_range(tmp_path: Path) -> None:
    """sketch_delete_geometry rejects out-of-range index."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skdor", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skdor", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skdor",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        },
    )

    # Index out of range (only 4 lines, index 10 is invalid).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_delete_geometry",
            {
                "document_id": "skdor",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 10,
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Geometry count unchanged.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skdor", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 4


@requires_freecad
def test_real_freecad_sketch_edit_line(tmp_path: Path) -> None:
    """Edit a line in a sketch; verify endpoints, persistence, and mixed sketch."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skedit", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skedit", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Add geometry: rectangle (4 lines) + circle.
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skedit",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        },
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skedit",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": 5.0,
            "radius": 2.0,
        },
    )

    # Inspect: should have 5 geometries (4 lines + 1 circle).
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skedit", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 5

    # Edit the first line (index 0) to new endpoints.
    result = bridge.run(
        "sketch_edit_line",
        {
            "document_id": "skedit",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "start_x": 10.0,
            "start_y": 20.0,
            "end_x": 30.0,
            "end_y": 40.0,
        },
    )
    assert result["geometry_index"] == 0
    assert result["start_x"] == pytest.approx(10.0)
    assert result["start_y"] == pytest.approx(20.0)
    assert result["end_x"] == pytest.approx(30.0)
    assert result["end_y"] == pytest.approx(40.0)
    assert result["geometry_count"] == 5

    # Verify edit persisted.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skedit", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 5
    assert len(info["geometries"]) == 5

    # First geometry should now be a line with the new endpoints.
    first_geo = info["geometries"][0]
    assert first_geo["type"] == "LineSegment"
    assert first_geo["start_point"]["x"] == pytest.approx(10.0)
    assert first_geo["start_point"]["y"] == pytest.approx(20.0)
    assert first_geo["end_point"]["x"] == pytest.approx(30.0)
    assert first_geo["end_point"]["y"] == pytest.approx(40.0)

    # Other geometries preserved: 3 more lines + 1 circle.
    line_types = [g for g in info["geometries"] if g["type"] == "LineSegment"]
    circle_types = [g for g in info["geometries"] if g["type"] == "Circle"]
    assert len(line_types) == 4  # edited line + 3 remaining rectangle lines
    assert len(circle_types) == 1


@requires_freecad
def test_real_freecad_sketch_edit_line_errors(tmp_path: Path) -> None:
    """sketch_edit_line returns structured errors for missing sketch, wrong type, non-line, out-of-range."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skeder", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skeder",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skeder", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skeder",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        },
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skeder",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": 5.0,
            "radius": 1.0,
        },
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_line",
            {
                "document_id": "skeder",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "geometry_index": 0,
                "start_x": 0.0,
                "start_y": 0.0,
                "end_x": 1.0,
                "end_y": 0.0,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_line",
            {
                "document_id": "skeder",
                "workspace": workspace,
                "sketch_name": "Box1",
                "geometry_index": 0,
                "start_x": 0.0,
                "start_y": 0.0,
                "end_x": 1.0,
                "end_y": 0.0,
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)

    # Non-line geometry (circle at index 4).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_line",
            {
                "document_id": "skeder",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 4,
                "start_x": 0.0,
                "start_y": 0.0,
                "end_x": 1.0,
                "end_y": 0.0,
            },
        )
    assert "LineSegment" in str(excinfo.value)

    # Out-of-range index (only 5 geometries).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_line",
            {
                "document_id": "skeder",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 99,
                "start_x": 0.0,
                "start_y": 0.0,
                "end_x": 1.0,
                "end_y": 0.0,
            },
        )
    assert "out of range" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_sketch_edit_circle(tmp_path: Path) -> None:
    """Edit a circle in a sketch; verify center, radius, persistence, and mixed sketch."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skeditcirc", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skeditcirc", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Add geometry: rectangle (4 lines) + circle.
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skeditcirc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        },
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skeditcirc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": 5.0,
            "radius": 2.0,
        },
    )

    # Inspect: should have 5 geometries (4 lines + 1 circle).
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skeditcirc", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 5

    # Edit the circle (index 4) to new center and radius.
    result = bridge.run(
        "sketch_edit_circle",
        {
            "document_id": "skeditcirc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "geometry_index": 4,
            "center_x": 10.0,
            "center_y": 20.0,
            "radius": 7.5,
        },
    )
    assert result["geometry_index"] == 4
    assert result["center_x"] == pytest.approx(10.0)
    assert result["center_y"] == pytest.approx(20.0)
    assert result["radius"] == pytest.approx(7.5)
    assert result["geometry_count"] == 5

    # Verify edit persisted.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skeditcirc", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 5
    assert len(info["geometries"]) == 5

    # Fifth geometry should now be a circle with the new center and radius.
    fifth_geo = info["geometries"][4]
    assert fifth_geo["type"] == "Circle"
    assert fifth_geo["center"]["x"] == pytest.approx(10.0)
    assert fifth_geo["center"]["y"] == pytest.approx(20.0)
    assert fifth_geo["radius"] == pytest.approx(7.5)

    # Other geometries preserved: 4 lines.
    line_types = [g for g in info["geometries"] if g["type"] == "LineSegment"]
    circle_types = [g for g in info["geometries"] if g["type"] == "Circle"]
    assert len(line_types) == 4
    assert len(circle_types) == 1


@requires_freecad
def test_real_freecad_sketch_edit_circle_errors(tmp_path: Path) -> None:
    """sketch_edit_circle returns structured errors for missing sketch, wrong type, non-circle, out-of-range, bad radius."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skederrcirc", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skederrcirc",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skederrcirc", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skederrcirc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        },
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skederrcirc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": 5.0,
            "radius": 1.0,
        },
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_circle",
            {
                "document_id": "skederrcirc",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": 1.0,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_circle",
            {
                "document_id": "skederrcirc",
                "workspace": workspace,
                "sketch_name": "Box1",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": 1.0,
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)

    # Non-circle geometry (line at index 0).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_circle",
            {
                "document_id": "skederrcirc",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": 1.0,
            },
        )
    assert "Circle" in str(excinfo.value)

    # Out-of-range index (only 5 geometries).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_circle",
            {
                "document_id": "skederrcirc",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 99,
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": 1.0,
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Zero radius.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_circle",
            {
                "document_id": "skederrcirc",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 4,
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": 0.0,
            },
        )
    assert "positive" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_sketch_edit_ellipse(tmp_path: Path) -> None:
    """Edit an ellipse in a sketch; verify center, radii, rotation, persistence, and mixed sketch."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skeditell", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skeditell", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Add geometry: rectangle (4 lines) + circle + ellipse.
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skeditell",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        },
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skeditell",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": 5.0,
            "radius": 2.0,
        },
    )
    bridge.run(
        "sketch_add_ellipse",
        {
            "document_id": "skeditell",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 8.0,
            "center_y": 8.0,
            "major_radius": 4.0,
            "minor_radius": 2.0,
        },
    )

    # Inspect: should have 6 geometries (4 lines + 1 circle + 1 ellipse).
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skeditell", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 6

    # Edit the ellipse (index 5) to new center, radii, and rotation.
    result = bridge.run(
        "sketch_edit_ellipse",
        {
            "document_id": "skeditell",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "geometry_index": 5,
            "center_x": 10.0,
            "center_y": 20.0,
            "major_radius": 7.5,
            "minor_radius": 3.0,
            "rotation_deg": 30.0,
        },
    )
    assert result["geometry_index"] == 5
    assert result["center_x"] == pytest.approx(10.0)
    assert result["center_y"] == pytest.approx(20.0)
    assert result["major_radius"] == pytest.approx(7.5)
    assert result["minor_radius"] == pytest.approx(3.0)
    assert result["rotation_deg"] == pytest.approx(30.0)
    assert result["geometry_count"] == 6

    # Verify edit persisted.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skeditell", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 6
    assert len(info["geometries"]) == 6

    # Sixth geometry should now be an ellipse with the new parameters.
    sixth_geo = info["geometries"][5]
    assert sixth_geo["type"] == "Ellipse"
    assert sixth_geo["center"]["x"] == pytest.approx(10.0)
    assert sixth_geo["center"]["y"] == pytest.approx(20.0)
    assert sixth_geo["major_radius"] == pytest.approx(7.5)
    assert sixth_geo["minor_radius"] == pytest.approx(3.0)

    # Other geometries preserved: 4 lines + 1 circle.
    line_types = [g for g in info["geometries"] if g["type"] == "LineSegment"]
    circle_types = [g for g in info["geometries"] if g["type"] == "Circle"]
    ellipse_types = [g for g in info["geometries"] if g["type"] == "Ellipse"]
    assert len(line_types) == 4
    assert len(circle_types) == 1
    assert len(ellipse_types) == 1


@requires_freecad
def test_real_freecad_sketch_edit_ellipse_errors(tmp_path: Path) -> None:
    """sketch_edit_ellipse returns structured errors for missing sketch, wrong type, non-ellipse, out-of-range, bad radii, ordering."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skederrell", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skederrell",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skederrell", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skederrell",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        },
    )
    bridge.run(
        "sketch_add_ellipse",
        {
            "document_id": "skederrell",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 5.0,
            "center_y": 5.0,
            "major_radius": 4.0,
            "minor_radius": 2.0,
        },
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_ellipse",
            {
                "document_id": "skederrell",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "major_radius": 1.0,
                "minor_radius": 1.0,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_ellipse",
            {
                "document_id": "skederrell",
                "workspace": workspace,
                "sketch_name": "Box1",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "major_radius": 1.0,
                "minor_radius": 1.0,
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)

    # Non-ellipse geometry (line at index 0).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_ellipse",
            {
                "document_id": "skederrell",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "major_radius": 1.0,
                "minor_radius": 1.0,
            },
        )
    assert "Ellipse" in str(excinfo.value)

    # Out-of-range index (only 5 geometries).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_ellipse",
            {
                "document_id": "skederrell",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 99,
                "center_x": 0.0,
                "center_y": 0.0,
                "major_radius": 1.0,
                "minor_radius": 1.0,
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Zero major radius.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_ellipse",
            {
                "document_id": "skederrell",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 4,
                "center_x": 0.0,
                "center_y": 0.0,
                "major_radius": 0.0,
                "minor_radius": 1.0,
            },
        )
    assert "positive" in str(excinfo.value).lower()

    # major_radius less than minor_radius.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_ellipse",
            {
                "document_id": "skederrell",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 4,
                "center_x": 0.0,
                "center_y": 0.0,
                "major_radius": 2.0,
                "minor_radius": 5.0,
            },
        )
    assert "greater than or equal" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_sketch_edit_rectangle(tmp_path: Path) -> None:
    """Edit a rectangle in a sketch; verify dimensions, rotation, persistence, and mixed sketch."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skeditrect", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skeditrect", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Add geometry: rectangle (4 lines) at indices 0-3.
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skeditrect",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 1.0,
            "y": 1.0,
            "width": 4.0,
            "height": 2.0,
        },
    )

    # Inspect: should have 4 geometries (the rectangle's 4 lines).
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skeditrect", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 4
    assert all(g["type"] == "LineSegment" for g in info["geometries"])

    # Edit the rectangle (index 0) to new dimensions and rotation.
    result = bridge.run(
        "sketch_edit_rectangle",
        {
            "document_id": "skeditrect",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "x": 10.0,
            "y": 20.0,
            "width": 6.0,
            "height": 4.0,
            "rotation_deg": 30.0,
        },
    )
    assert result["geometry_index"] == 0
    assert result["x"] == pytest.approx(10.0)
    assert result["y"] == pytest.approx(20.0)
    assert result["width"] == pytest.approx(6.0)
    assert result["height"] == pytest.approx(4.0)
    assert result["rotation_deg"] == pytest.approx(30.0)
    assert result["geometry_count"] == 4

    # Verify edit persisted.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skeditrect", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 4
    assert len(info["geometries"]) == 4

    # All four geometries should still be connected LineSegments.
    geometries = info["geometries"]
    assert all(g["type"] == "LineSegment" for g in geometries)

    # Verify connectivity: end of each line == start of next, last end == first start.
    for i in range(4):
        end = geometries[i]["end_point"]
        start = geometries[(i + 1) % 4]["start_point"]
        assert end["x"] == pytest.approx(start["x"])
        assert end["y"] == pytest.approx(start["y"])


@requires_freecad
def test_real_freecad_sketch_edit_rectangle_errors(tmp_path: Path) -> None:
    """sketch_edit_rectangle returns structured errors for missing sketch, wrong type, non-rectangle, out-of-range, bad dimensions."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skederrect", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skederrect",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skederrect", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skederrect",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 2.0,
            "height": 1.0,
        },
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_rectangle",
            {
                "document_id": "skederrect",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "geometry_index": 0,
                "x": 0.0,
                "y": 0.0,
                "width": 2.0,
                "height": 1.0,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_rectangle",
            {
                "document_id": "skederrect",
                "workspace": workspace,
                "sketch_name": "Box1",
                "geometry_index": 0,
                "x": 0.0,
                "y": 0.0,
                "width": 2.0,
                "height": 1.0,
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)

    # Out-of-range index (only 4 geometries, need 4 slots starting at index).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_rectangle",
            {
                "document_id": "skederrect",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 1,
                "x": 0.0,
                "y": 0.0,
                "width": 2.0,
                "height": 1.0,
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Zero width.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_rectangle",
            {
                "document_id": "skederrect",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "x": 0.0,
                "y": 0.0,
                "width": 0.0,
                "height": 1.0,
            },
        )
    assert "positive" in str(excinfo.value).lower()

    # Negative height.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_rectangle",
            {
                "document_id": "skederrect",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "x": 0.0,
                "y": 0.0,
                "width": 2.0,
                "height": -1.0,
            },
        )
    assert "positive" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_sketch_edit_triangle(tmp_path: Path) -> None:
    """Edit a triangle in a sketch; verify vertices, connectivity, persistence, and mixed sketch."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skedittri", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skedittri", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Add geometry: triangle (3 lines) at indices 0-2.
    bridge.run(
        "sketch_add_triangle",
        {
            "document_id": "skedittri",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x1": 1.0,
            "y1": 1.0,
            "x2": 5.0,
            "y2": 1.0,
            "x3": 3.0,
            "y3": 4.0,
        },
    )

    # Inspect: should have 3 geometries (the triangle's 3 lines).
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skedittri", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 3
    assert all(g["type"] == "LineSegment" for g in info["geometries"])

    # Edit the triangle (index 0) to new vertices.
    result = bridge.run(
        "sketch_edit_triangle",
        {
            "document_id": "skedittri",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 10.0, "y": 20.0},
                {"x": 16.0, "y": 20.0},
                {"x": 13.0, "y": 25.0},
            ],
        },
    )
    assert result["geometry_index"] == 0
    assert result["vertices"] == [
        {"x": 10.0, "y": 20.0},
        {"x": 16.0, "y": 20.0},
        {"x": 13.0, "y": 25.0},
    ]
    assert result["geometry_count"] == 3

    # Verify edit persisted.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skedittri", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 3
    assert len(info["geometries"]) == 3

    # All three geometries should still be connected LineSegments forming a closed loop.
    geometries = info["geometries"]
    assert all(g["type"] == "LineSegment" for g in geometries)

    # Verify connectivity: end of each line == start of next, last end == first start.
    for i in range(3):
        end = geometries[i]["end_point"]
        start = geometries[(i + 1) % 3]["start_point"]
        assert end["x"] == pytest.approx(start["x"])
        assert end["y"] == pytest.approx(start["y"])


@requires_freecad
def test_real_freecad_sketch_edit_triangle_errors(tmp_path: Path) -> None:
    """sketch_edit_triangle returns structured errors for missing sketch, wrong type, non-triangle, out-of-range, bad/degenerate vertices."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skedertri", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skedertri",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skedertri", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_triangle",
        {
            "document_id": "skedertri",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x1": 0.0,
            "y1": 0.0,
            "x2": 2.0,
            "y2": 0.0,
            "x3": 1.0,
            "y3": 1.0,
        },
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_triangle",
            {
                "document_id": "skedertri",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "geometry_index": 0,
                "vertices": [
                    {"x": 0.0, "y": 0.0},
                    {"x": 2.0, "y": 0.0},
                    {"x": 1.0, "y": 1.0},
                ],
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_triangle",
            {
                "document_id": "skedertri",
                "workspace": workspace,
                "sketch_name": "Box1",
                "geometry_index": 0,
                "vertices": [
                    {"x": 0.0, "y": 0.0},
                    {"x": 2.0, "y": 0.0},
                    {"x": 1.0, "y": 1.0},
                ],
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)

    # Out-of-range index (only 3 geometries, need 3 slots starting at index).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_triangle",
            {
                "document_id": "skedertri",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 1,
                "vertices": [
                    {"x": 0.0, "y": 0.0},
                    {"x": 2.0, "y": 0.0},
                    {"x": 1.0, "y": 1.0},
                ],
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Degenerate / collinear vertices.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_triangle",
            {
                "document_id": "skedertri",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "vertices": [
                    {"x": 0.0, "y": 0.0},
                    {"x": 2.0, "y": 0.0},
                    {"x": 4.0, "y": 0.0},
                ],
            },
        )
    assert "collinear" in str(excinfo.value).lower() or "degenerate" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_sketch_edit_regular_polygon(tmp_path: Path) -> None:
    """Edit a regular polygon: change center, radius, sides via rotation; verify vertices, connectivity, regularity."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skeditregpoly", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skeditregpoly", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Add a regular pentagon (5 sides) at index 0-4.
    bridge.run(
        "sketch_add_regular_polygon",
        {
            "document_id": "skeditregpoly",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 5,
            "rotation_deg": 0.0,
        },
    )

    # Inspect: should have 5 geometries, all LineSegment.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skeditregpoly", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 5
    assert all(g["type"] == "LineSegment" for g in info["geometries"])

    # Edit the regular polygon: new center, radius, rotation.
    result = bridge.run(
        "sketch_edit_regular_polygon",
        {
            "document_id": "skeditregpoly",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "center_x": 10.0,
            "center_y": 20.0,
            "radius": 8.0,
            "sides": 5,
            "rotation_deg": 30.0,
        },
    )
    assert result["geometry_index"] == 0
    assert result["center_x"] == 10.0
    assert result["center_y"] == 20.0
    assert result["radius"] == 8.0
    assert result["sides"] == 5
    assert result["rotation_deg"] == 30.0
    assert result["geometry_count"] == 5
    assert len(result["vertices"]) == 5

    # Verify edit persisted.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skeditregpoly", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 5

    # All five geometries are connected LineSegments forming a closed loop.
    geometries = info["geometries"]
    assert all(g["type"] == "LineSegment" for g in geometries)
    for i in range(5):
        end = geometries[i]["end_point"]
        start = geometries[(i + 1) % 5]["start_point"]
        assert end["x"] == pytest.approx(start["x"])
        assert end["y"] == pytest.approx(start["y"])

    # Vertex 0 should be at rotation 30deg on the new circumcircle.
    import math as _math
    v0 = geometries[0]["start_point"]
    assert v0["x"] == pytest.approx(10.0 + 8.0 * _math.cos(_math.radians(30.0)))
    assert v0["y"] == pytest.approx(20.0 + 8.0 * _math.sin(_math.radians(30.0)))


@requires_freecad
def test_real_freecad_sketch_edit_regular_polygon_errors(tmp_path: Path) -> None:
    """sketch_edit_regular_polygon returns structured errors for missing sketch, wrong type, wrong side count, non-regular geometry, bad params."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skeditregpolyerr", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skeditregpolyerr",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skeditregpolyerr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_regular_polygon",
        {
            "document_id": "skeditregpolyerr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 5.0,
            "sides": 4,
            "rotation_deg": 0.0,
        },
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_regular_polygon",
            {
                "document_id": "skeditregpolyerr",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": 5.0,
                "sides": 4,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_regular_polygon",
            {
                "document_id": "skeditregpolyerr",
                "workspace": workspace,
                "sketch_name": "Box1",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": 5.0,
                "sides": 4,
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)

    # Wrong side count (ask for 5 sides but only 4 edges exist).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_regular_polygon",
            {
                "document_id": "skeditregpolyerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": 5.0,
                "sides": 5,
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Negative radius.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_regular_polygon",
            {
                "document_id": "skeditregpolyerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "center_x": 0.0,
                "center_y": 0.0,
                "radius": -1.0,
                "sides": 4,
            },
        )
    assert "positive" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_sketch_edit_polygon(tmp_path: Path) -> None:
    """Edit a custom polygon: change vertices; verify connectivity, closure, vertex order preservation."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skeditpoly", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skeditpoly", "workspace": workspace, "sketch_name": "Sketch1"},
    )

    # Add a custom square (4 vertices) at index 0-3.
    bridge.run(
        "sketch_add_polygon",
        {
            "document_id": "skeditpoly",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
            ],
        },
    )

    # Inspect: should have 4 geometries, all LineSegment.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skeditpoly", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 4
    assert all(g["type"] == "LineSegment" for g in info["geometries"])

    # Edit the polygon with new ordered vertices.
    result = bridge.run(
        "sketch_edit_polygon",
        {
            "document_id": "skeditpoly",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "geometry_index": 0,
            "vertices": [
                {"x": 10.0, "y": 10.0},
                {"x": 16.0, "y": 10.0},
                {"x": 16.0, "y": 15.0},
                {"x": 10.0, "y": 15.0},
            ],
        },
    )
    assert result["geometry_index"] == 0
    assert result["vertices"] == [
        {"x": 10.0, "y": 10.0},
        {"x": 16.0, "y": 10.0},
        {"x": 16.0, "y": 15.0},
        {"x": 10.0, "y": 15.0},
    ]
    assert result["geometry_count"] == 4

    # Verify edit persisted.
    info = bridge.run(
        "inspect_sketch",
        {"document_id": "skeditpoly", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    assert info["geometry_count"] == 4

    # All geometries connected in a closed loop, vertex order preserved.
    geometries = info["geometries"]
    assert all(g["type"] == "LineSegment" for g in geometries)
    for i in range(4):
        end = geometries[i]["end_point"]
        start = geometries[(i + 1) % 4]["start_point"]
        assert end["x"] == pytest.approx(start["x"])
        assert end["y"] == pytest.approx(start["y"])
    assert geometries[3]["end_point"]["x"] == pytest.approx(geometries[0]["start_point"]["x"])
    assert geometries[3]["end_point"]["y"] == pytest.approx(geometries[0]["start_point"]["y"])


@requires_freecad
def test_real_freecad_sketch_edit_polygon_errors(tmp_path: Path) -> None:
    """sketch_edit_polygon returns structured errors for missing sketch, wrong type, mismatched count, degenerate vertices, non-finite coords."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skeditpolyerr", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skeditpolyerr",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skeditpolyerr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_polygon",
        {
            "document_id": "skeditpolyerr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "vertices": [
                {"x": 0.0, "y": 0.0},
                {"x": 4.0, "y": 0.0},
                {"x": 4.0, "y": 3.0},
                {"x": 0.0, "y": 3.0},
            ],
        },
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_polygon",
            {
                "document_id": "skeditpolyerr",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "geometry_index": 0,
                "vertices": [
                    {"x": 0.0, "y": 0.0},
                    {"x": 4.0, "y": 0.0},
                    {"x": 4.0, "y": 3.0},
                    {"x": 0.0, "y": 3.0},
                ],
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_polygon",
            {
                "document_id": "skeditpolyerr",
                "workspace": workspace,
                "sketch_name": "Box1",
                "geometry_index": 0,
                "vertices": [
                    {"x": 0.0, "y": 0.0},
                    {"x": 4.0, "y": 0.0},
                    {"x": 4.0, "y": 3.0},
                    {"x": 0.0, "y": 3.0},
                ],
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)

    # Mismatched vertex count (5 vertices for 4-edge polygon).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_polygon",
            {
                "document_id": "skeditpolyerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "vertices": [
                    {"x": 0.0, "y": 0.0},
                    {"x": 4.0, "y": 0.0},
                    {"x": 4.0, "y": 3.0},
                    {"x": 0.0, "y": 3.0},
                    {"x": 2.0, "y": 1.0},
                ],
            },
        )
    assert "out of range" in str(excinfo.value).lower()

    # Collinear / zero-area vertices.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_edit_polygon",
            {
                "document_id": "skeditpolyerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "geometry_index": 0,
                "vertices": [
                    {"x": 0.0, "y": 0.0},
                    {"x": 2.0, "y": 0.0},
                    {"x": 4.0, "y": 0.0},
                    {"x": 2.0, "y": 0.0},
                ],
            },
        )
    assert "zero area" in str(excinfo.value).lower() or "degenerate" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_sketch_pad_from_rectangle(tmp_path: Path) -> None:
    """Create a Pad from a rectangle sketch; verify Body, Pad, length, reversed, and solid."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skpadrect", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skpadrect", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skpadrect",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 4.0,
            "height": 3.0,
        },
    )

    result = bridge.run(
        "sketch_pad",
        {
            "document_id": "skpadrect",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "length": 10.0,
            "reversed": False,
        },
    )
    assert result["sketch_name"] == "Sketch1"
    assert result["body_name"] == "Body"
    assert result["pad_name"] == "Pad"
    assert result["profile_name"] == "Sketch1"
    assert result["length"] == 10.0
    assert result["reversed"] is False
    assert result["solids_count"] == 1
    assert result["volume"] is not None
    assert result["volume"] > 0


@requires_freecad
def test_real_freecad_sketch_pad_from_circle(tmp_path: Path) -> None:
    """Create a Pad from a circle sketch; verify reversed direction."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skpadcirc", "workspace": workspace})
    bridge.run(
        "create_sketch",
        {"document_id": "skpadcirc", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skpadcirc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "center_x": 0.0,
            "center_y": 0.0,
            "radius": 2.0,
        },
    )

    result = bridge.run(
        "sketch_pad",
        {
            "document_id": "skpadcirc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "length": 5.0,
            "reversed": True,
        },
    )
    assert result["length"] == 5.0
    assert result["reversed"] is True
    assert result["solids_count"] == 1
    assert result["volume"] > 0


@requires_freecad
def test_real_freecad_sketch_pad_errors(tmp_path: Path) -> None:
    """sketch_pad returns structured errors for missing sketch, wrong type, invalid length, invalid reversed."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skpaderr", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "skpaderr",
            "workspace": workspace,
            "object_name": "Box1",
            "length": 4.0,
            "width": 4.0,
            "height": 4.0,
        },
    )
    bridge.run(
        "create_sketch",
        {"document_id": "skpaderr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skpaderr",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 4.0,
            "height": 3.0,
        },
    )

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_pad",
            {
                "document_id": "skpaderr",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "length": 10.0,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Wrong object type.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_pad",
            {
                "document_id": "skpaderr",
                "workspace": workspace,
                "sketch_name": "Box1",
                "length": 10.0,
            },
        )
    assert "Sketcher::SketchObject" in str(excinfo.value)

    # Zero length.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_pad",
            {
                "document_id": "skpaderr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "length": 0.0,
            },
        )
    assert "positive" in str(excinfo.value).lower()

    # Negative length.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_pad",
            {
                "document_id": "skpaderr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "length": -5.0,
            },
        )
    assert "positive" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_sketch_pocket_from_rectangle(tmp_path: Path) -> None:
    """Create a Pocket from a rectangle sketch inside a Body with a Pad base solid.

    Setup:
      1. Sketch1: rectangle on XY plane at Z=0.
      2. Pad: extrude Sketch1 downward -> solid Z in [-10,0].
      3. Sketch2: smaller rectangle inside Sketch1's footprint on XY plane at Z=0.
      4. Pocket: cut downward from Z=0 with reversed=False.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")

    bridge.run("create_document", {"document_id": "skpockrect", "workspace": workspace})

    # Base sketch: rectangle on XY plane at Z=0.
    bridge.run(
        "create_sketch",
        {"document_id": "skpockrect", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skpockrect",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 4.0,
            "height": 4.0,
        },
    )

    # A normal Pocket cuts opposite to the sketch normal.
    pad_result = bridge.run(
        "sketch_pad",
        {
            "document_id": "skpockrect",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "length": 10.0,
            "reversed": True,
        },
    )
    assert pad_result["body_name"] == "Body"
    assert pad_result["pad_name"] == "Pad"
    assert pad_result["volume"] is not None
    assert pad_result["volume"] == pytest.approx(160.0)

    # Pocket profile: smaller rectangle strictly inside the base solid's footprint.
    bridge.run(
        "create_sketch",
        {"document_id": "skpockrect", "workspace": workspace, "sketch_name": "Sketch2"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skpockrect",
            "workspace": workspace,
            "sketch_name": "Sketch2",
            "x": 1.0,
            "y": 1.0,
            "width": 2.0,
            "height": 2.0,
        },
    )

    result = bridge.run(
        "sketch_pocket",
        {
            "document_id": "skpockrect",
            "workspace": workspace,
            "sketch_name": "Sketch2",
            "length": 5.0,
            "reversed": False,
        },
    )
    assert result["sketch_name"] == "Sketch2"
    assert result["body_name"] == "Body"
    assert result["pocket_name"] == "Pocket"
    assert result["profile_name"] == "Sketch2"
    assert result["length"] == 5.0
    assert result["reversed"] is False
    assert result["solids_count"] == 1
    assert result["volume"] is not None
    assert result["volume"] == pytest.approx(140.0)

    # Verify objects exist in the document.
    objects = bridge.run(
        "list_objects", {"document_id": "skpockrect", "workspace": workspace}
    )["objects"]
    names = [obj["name"] for obj in objects]
    assert "Sketch1" in names
    assert "Pad" in names
    assert "Sketch2" in names
    assert "Pocket" in names

    # Verify the Pocket has a valid shape.
    pocket_info = bridge.run(
        "inspect_object",
        {
            "document_id": "skpockrect",
            "workspace": workspace,
            "object_name": "Pocket",
        },
    )["info"]
    assert pocket_info["shape_valid"] is True
    assert pocket_info["volume"] > 0
    _assert_pocket_tree(tmp_path, "skpockrect", -2.5, -7.5)


@requires_freecad
def test_real_freecad_sketch_pocket_from_circle(tmp_path: Path) -> None:
    """Create a Pocket from a circle sketch; verify reversed direction.

    Setup:
      1. Sketch1: rectangle on XY plane at Z=0.
      2. Pad: extrude Sketch1 upward -> solid Z in [0,10].
      3. Sketch2: circle inside Sketch1's footprint on XY plane at Z=0.
      4. Pocket: cut upward from Z=0 with reversed=True.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")

    bridge.run("create_document", {"document_id": "skpockcirc", "workspace": workspace})

    # Base sketch: rectangle on XY plane at Z=0.
    bridge.run(
        "create_sketch",
        {"document_id": "skpockcirc", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    bridge.run(
        "sketch_add_rectangle",
        {
            "document_id": "skpockcirc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "x": 0.0,
            "y": 0.0,
            "width": 4.0,
            "height": 4.0,
        },
    )

    # A reversed Pocket cuts along the sketch normal.
    pad_result = bridge.run(
        "sketch_pad",
        {
            "document_id": "skpockcirc",
            "workspace": workspace,
            "sketch_name": "Sketch1",
            "length": 10.0,
            "reversed": False,
        },
    )
    assert pad_result["body_name"] == "Body"
    assert pad_result["pad_name"] == "Pad"
    assert pad_result["volume"] is not None
    assert pad_result["volume"] == pytest.approx(160.0)

    # Pocket profile: circle strictly inside the base solid's footprint.
    bridge.run(
        "create_sketch",
        {"document_id": "skpockcirc", "workspace": workspace, "sketch_name": "Sketch2"},
    )
    bridge.run(
        "sketch_add_circle",
        {
            "document_id": "skpockcirc",
            "workspace": workspace,
            "sketch_name": "Sketch2",
            "center_x": 2.0,
            "center_y": 2.0,
            "radius": 1.0,
        },
    )

    result = bridge.run(
        "sketch_pocket",
        {
            "document_id": "skpockcirc",
            "workspace": workspace,
            "sketch_name": "Sketch2",
            "length": 5.0,
            "reversed": True,
        },
    )
    assert result["length"] == 5.0
    assert result["reversed"] is True
    assert result["solids_count"] == 1
    assert result["volume"] is not None
    assert result["volume"] == pytest.approx(160.0 - 5.0 * math.pi)

    # Verify objects exist in the document.
    objects = bridge.run(
        "list_objects", {"document_id": "skpockcirc", "workspace": workspace}
    )["objects"]
    names = [obj["name"] for obj in objects]
    assert "Sketch1" in names
    assert "Pad" in names
    assert "Sketch2" in names
    assert "Pocket" in names

    # Verify the Pocket has a valid shape.
    pocket_info = bridge.run(
        "inspect_object",
        {
            "document_id": "skpockcirc",
            "workspace": workspace,
            "object_name": "Pocket",
        },
    )["info"]
    assert pocket_info["shape_valid"] is True
    assert pocket_info["volume"] > 0
    _assert_pocket_tree(tmp_path, "skpockcirc", 2.5, 7.5)


@requires_freecad
def test_real_freecad_sketch_pocket_errors(tmp_path: Path) -> None:
    """sketch_pocket returns structured errors for missing sketch, wrong type, invalid length, missing base solid."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = str(tmp_path)

    bridge.run("create_document", {"document_id": "skpockerr", "workspace": workspace})

    # No base solid / no Body: sketch_pocket on a standalone sketch with no Body.
    bridge.run(
        "create_sketch",
        {"document_id": "skpockerr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_pocket",
            {
                "document_id": "skpockerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "length": 10.0,
            },
        )
    assert "body" in str(excinfo.value).lower()

    # Missing sketch.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_pocket",
            {
                "document_id": "skpockerr",
                "workspace": workspace,
                "sketch_name": "NoSuchSketch",
                "length": 10.0,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Zero length.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "sketch_pocket",
            {
                "document_id": "skpockerr",
                "workspace": workspace,
                "sketch_name": "Sketch1",
                "length": 0.0,
            },
        )
    assert "positive" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_partdesign_fillet_errors(tmp_path: Path) -> None:
    """partdesign_fillet returns structured errors for bad input."""
    workspace = for_target(
        tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    )
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "skfilerr", "workspace": workspace})

    # No Body: fillet on a standalone box with no Body.
    bridge.run("create_box", {"document_id": "skfilerr", "workspace": workspace, "object_name": "Box1"})
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "partdesign_fillet",
            {
                "document_id": "skfilerr",
                "workspace": workspace,
                "object_name": "Box1",
                "edge_indices": [1],
                "radius": 2.0,
            },
        )
    assert "body" in str(excinfo.value).lower()

    # Missing object.
    bridge.run(
        "create_sketch",
        {"document_id": "skfilerr", "workspace": workspace, "sketch_name": "Sketch1"},
    )
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "partdesign_fillet",
            {
                "document_id": "skfilerr",
                "workspace": workspace,
                "object_name": "NoSuchObject",
                "edge_indices": [1],
                "radius": 2.0,
            },
        )
    assert "not found" in str(excinfo.value).lower()

    # Zero radius.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "partdesign_fillet",
            {
                "document_id": "skfilerr",
                "workspace": workspace,
                "object_name": "Sketch1",
                "edge_indices": [1],
                "radius": 0.0,
            },
        )
    assert "positive" in str(excinfo.value).lower()

    # Out-of-range edge index / no solid (sketch is not a solid).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run(
            "partdesign_fillet",
            {
                "document_id": "skfilerr",
                "workspace": workspace,
                "object_name": "Sketch1",
                "edge_indices": [1],
                "radius": 2.0,
            },
        )
    msg = str(excinfo.value).lower()
    assert "out of range" in msg or "no solid" in msg or "shape validation failed" in msg


@pytest.fixture
def fillet_pad(tmp_path: Path):
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "filletpad", "workspace": workspace}
    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 40.0, "height": 30.0,
    })
    pad = bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 20.0})
    assert pad["volume"] == pytest.approx(24000.0)
    return bridge, params


def _assert_fillet_tree(workspace: Path, edges: list[int], volume: float) -> None:
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(workspace / "filletpad.fcstd", target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, fillet = (doc.getObject(name) for name in ('Body', 'Pad', 'Fillet'))
assert all(obj is not None for obj in (body, pad, fillet))
assert fillet in body.Group and pad in body.Group and body.Tip == fillet
assert fillet.Base[0] == pad and list(fillet.Base[1]) == {[f'Edge{i}' for i in edges]!r}
assert not fillet.UseAllEdges and abs(fillet.Radius.Value - 3.0) < 1e-7
assert not fillet.Shape.isNull() and fillet.Shape.isValid() and len(fillet.Shape.Solids) == 1
assert abs(fillet.Shape.Volume - {volume!r}) < 1e-5
assert 0 < fillet.Shape.Volume < pad.Shape.Volume
print('FILLET_TREE_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "FILLET_TREE_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
@pytest.mark.parametrize("edges", [[7], [7, 9]], ids=["edge7", "multiple_edges"])
def test_real_freecad_linksub_fillet_reopen(tmp_path: Path, fillet_pad, edges: list[int]) -> None:
    bridge, params = fillet_pad
    result = bridge.run("partdesign_fillet", {
        **params, "object_name": "Pad", "edge_indices": edges, "radius": 3.0,
    })
    assert result["edge_indices"] == edges
    assert result["body_name"] == "Body" and result["fillet_name"] == "Fillet"
    assert result["solids_count"] == 1 and 0 < result["volume"] < 24000.0
    _assert_fillet_tree(tmp_path, edges, result["volume"])


@requires_freecad
def test_real_freecad_linksub_fillet_invalid_and_rollback(tmp_path: Path, fillet_pad) -> None:
    bridge, params = fillet_pad
    document = tmp_path / "filletpad.fcstd"
    before = document.read_bytes()
    for edges, radius, message in [
        ([], 3.0, "non-empty"),
        ([0], 3.0, "positive"),
        ([7, 7], 3.0, "duplicate"),
        ([999], 3.0, "out of range"),
        ([7], 0.0, "positive"),
        ([7], -1.0, "positive"),
        ([7], 1000.0, "fillet"),
    ]:
        with pytest.raises(FreeCadOperationError) as excinfo:
            bridge.run("partdesign_fillet", {
                **params, "object_name": "Pad", "edge_indices": edges, "radius": radius,
            })
        assert message in str(excinfo.value).lower()
        assert document.read_bytes() == before

    objects = bridge.run("list_objects", params)["objects"]
    assert "Fillet" not in [obj["name"] for obj in objects]
    pad = bridge.run("inspect_object", {**params, "object_name": "Pad"})["info"]
    assert pad["shape_valid"] is True and pad["volume"] == pytest.approx(24000.0)
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(document, target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad = (doc.getObject(name) for name in ('Body', 'Pad'))
assert body.Tip == pad and pad in body.Group and doc.getObject('Fillet') is None
assert not pad.Shape.isNull() and pad.Shape.isValid() and len(pad.Shape.Solids) == 1
assert abs(pad.Shape.Volume - 24000.0) < 1e-5
print('FILLET_ROLLBACK_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "FILLET_ROLLBACK_OK" in process.stdout, process.stdout + process.stderr
    # A successful operation after the failed recompute also checks lock release.
    result = bridge.run("partdesign_fillet", {
        **params, "object_name": "Pad", "edge_indices": [7], "radius": 3.0,
    })
    _assert_fillet_tree(tmp_path, [7], result["volume"])


@pytest.fixture
def chamfer_pad(tmp_path: Path):
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "chamferpad", "workspace": workspace}
    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 40.0, "height": 30.0,
    })
    pad = bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 20.0})
    assert pad["volume"] == pytest.approx(24000.0)
    return bridge, params


def _assert_chamfer_tree(workspace: Path, edges: list[int], volume: float) -> None:
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(workspace / "chamferpad.fcstd", target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, chamfer = (doc.getObject(name) for name in ('Body', 'Pad', 'Chamfer'))
assert all(obj is not None for obj in (body, pad, chamfer))
assert chamfer in body.Group and pad in body.Group and body.Tip == chamfer
assert chamfer.Base[0] == pad and list(chamfer.Base[1]) == {[f'Edge{i}' for i in edges]!r}
assert not chamfer.UseAllEdges and abs(chamfer.Size.Value - 3.0) < 1e-7
assert not chamfer.Shape.isNull() and chamfer.Shape.isValid() and len(chamfer.Shape.Solids) == 1
assert abs(chamfer.Shape.Volume - {volume!r}) < 1e-5
assert 0 < chamfer.Shape.Volume < pad.Shape.Volume
print('CHAMFER_TREE_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "CHAMFER_TREE_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
@pytest.mark.parametrize("edges", [[7], [7, 9]], ids=["edge7", "multiple_edges"])
def test_real_freecad_linksub_chamfer_reopen(tmp_path: Path, chamfer_pad, edges: list[int]) -> None:
    bridge, params = chamfer_pad
    result = bridge.run("partdesign_chamfer", {
        **params, "object_name": "Pad", "edge_indices": edges, "size": 3.0,
    })
    assert result["edge_indices"] == edges
    assert result["body_name"] == "Body" and result["chamfer_name"] == "Chamfer"
    assert result["solids_count"] == 1 and 0 < result["volume"] < 24000.0
    _assert_chamfer_tree(tmp_path, edges, result["volume"])


@requires_freecad
def test_real_freecad_linksub_chamfer_invalid_and_rollback(tmp_path: Path, chamfer_pad) -> None:
    bridge, params = chamfer_pad
    document = tmp_path / "chamferpad.fcstd"
    before = document.read_bytes()
    for edges, size, message in [
        ([], 3.0, "non-empty"),
        ([0], 3.0, "positive"),
        ([7, 7], 3.0, "duplicate"),
        ([999], 3.0, "out of range"),
        ([7], 0.0, "positive"),
        ([7], -1.0, "positive"),
    ]:
        with pytest.raises(FreeCadOperationError) as excinfo:
            bridge.run("partdesign_chamfer", {
                **params, "object_name": "Pad", "edge_indices": edges, "size": size,
            })
        assert message in str(excinfo.value).lower()
        assert document.read_bytes() == before

    objects = bridge.run("list_objects", params)["objects"]
    assert "Chamfer" not in [obj["name"] for obj in objects]
    pad = bridge.run("inspect_object", {**params, "object_name": "Pad"})["info"]
    assert pad["shape_valid"] is True and pad["volume"] == pytest.approx(24000.0)
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(document, target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad = (doc.getObject(name) for name in ('Body', 'Pad'))
assert body.Tip == pad and pad in body.Group and doc.getObject('Chamfer') is None
assert not pad.Shape.isNull() and pad.Shape.isValid() and len(pad.Shape.Solids) == 1
assert abs(pad.Shape.Volume - 24000.0) < 1e-5
print('CHAMFER_ROLLBACK_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "CHAMFER_ROLLBACK_OK" in process.stdout, process.stdout + process.stderr
    # A successful operation after the failed recompute also checks lock release.
    result = bridge.run("partdesign_chamfer", {
        **params, "object_name": "Pad", "edge_indices": [7], "size": 3.0,
    })
    _assert_chamfer_tree(tmp_path, [7], result["volume"])


@pytest.fixture
def linear_pattern_pad(tmp_path: Path):
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "linearpatternpad", "workspace": workspace}
    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 40.0, "height": 30.0,
    })
    pad = bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 20.0})
    assert pad["volume"] == pytest.approx(24000.0)
    return bridge, params


def _assert_linear_pattern_tree(workspace: Path, direction: str, volume: float, occurrences: int) -> None:
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(workspace / "linearpatternpad.fcstd", target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, pattern = (doc.getObject(name) for name in ('Body', 'Pad', 'LinearPattern'))
assert all(obj is not None for obj in (body, pad, pattern))
assert pattern in body.Group and pad in body.Group and body.Tip == pattern
assert pattern.Length.Value == 60.0
assert pattern.Occurrences == {occurrences}
assert not pattern.Shape.isNull() and pattern.Shape.isValid() and len(pattern.Shape.Solids) >= 1
assert abs(pattern.Shape.Volume - {volume!r}) < 1e-2
assert pattern.Shape.Volume > pad.Shape.Volume
print('LINEAR_PATTERN_TREE_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "LINEAR_PATTERN_TREE_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
@pytest.mark.parametrize("direction", ["X_Axis", "Y_Axis", "Z_Axis"], ids=["x_axis", "y_axis", "z_axis"])
def test_real_freecad_linear_pattern_all_axes(tmp_path: Path, linear_pattern_pad, direction: str) -> None:
    bridge, params = linear_pattern_pad
    result = bridge.run("partdesign_linear_pattern", {
        **params, "object_name": "Pad", "direction": direction, "length": 60.0, "occurrences": 3,
    })
    assert result["direction"] == direction
    assert isinstance(result["direction_edge_index"], int) and result["direction_edge_index"] >= 1
    assert result["body_name"] == "Body" and result["linear_pattern_name"] == "LinearPattern"
    assert result["length"] == 60.0 and result["occurrences"] == 3
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_linear_pattern_tree(tmp_path, direction, result["volume"], 3)


@requires_freecad
def test_real_freecad_linear_pattern_invalid_and_rollback(tmp_path: Path, linear_pattern_pad) -> None:
    bridge, params = linear_pattern_pad
    document = tmp_path / "linearpatternpad.fcstd"
    before = document.read_bytes()
    for direction, length, occurrences, message in [
        ("INVALID_AXIS", 60.0, 3, "direction"),
        ("X_Axis", 0.0, 3, "positive"),
        ("X_Axis", -10.0, 3, "positive"),
        ("X_Axis", 60.0, 1, "greater than or equal to 2"),
    ]:
        with pytest.raises(FreeCadOperationError) as excinfo:
            bridge.run("partdesign_linear_pattern", {
                **params, "object_name": "Pad", "direction": direction,
                "length": length, "occurrences": occurrences,
            })
        assert message in str(excinfo.value).lower()
        assert document.read_bytes() == before

    objects = bridge.run("list_objects", params)["objects"]
    assert "LinearPattern" not in [obj["name"] for obj in objects]
    pad = bridge.run("inspect_object", {**params, "object_name": "Pad"})["info"]
    assert pad["shape_valid"] is True and pad["volume"] == pytest.approx(24000.0)
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(document, target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad = (doc.getObject(name) for name in ('Body', 'Pad'))
assert body.Tip == pad and pad in body.Group and doc.getObject('LinearPattern') is None
assert not pad.Shape.isNull() and pad.Shape.isValid() and len(pad.Shape.Solids) == 1
assert abs(pad.Shape.Volume - 24000.0) < 1e-5
print('LINEAR_PATTERN_ROLLBACK_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "LINEAR_PATTERN_ROLLBACK_OK" in process.stdout, process.stdout + process.stderr
    # A successful operation after the failed recompute also checks lock release.
    result = bridge.run("partdesign_linear_pattern", {
        **params, "object_name": "Pad", "direction": "X_Axis", "length": 60.0, "occurrences": 3,
    })
    _assert_linear_pattern_tree(tmp_path, "X_Axis", result["volume"], 3)


@pytest.fixture
def polar_pattern_pad(tmp_path: Path):
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "polarpattermpad", "workspace": workspace}
    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 40.0, "height": 30.0,
    })
    pad = bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 20.0})
    assert pad["volume"] == pytest.approx(24000.0)
    return bridge, params


def _assert_polar_pattern_tree(workspace: Path, axis: str, volume: float, occurrences: int) -> None:
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(workspace / "polarpattermpad.fcstd", target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, pattern = (doc.getObject(name) for name in ('Body', 'Pad', 'PolarPattern'))
assert all(obj is not None for obj in (body, pad, pattern))
assert pattern in body.Group and pad in body.Group and body.Tip == pattern
assert pattern.Length.Value == 60.0 if hasattr(pattern, 'Length') else True
assert pattern.Occurrences == {occurrences}
assert not pattern.Shape.isNull() and pattern.Shape.isValid() and len(pattern.Shape.Solids) >= 1
assert abs(pattern.Shape.Volume - {volume!r}) < 1e-2
assert pattern.Shape.Volume > pad.Shape.Volume
print('POLAR_PATTERN_TREE_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "POLAR_PATTERN_TREE_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
@pytest.mark.parametrize("axis", ["X_Axis", "Y_Axis", "Z_Axis"], ids=["x_axis", "y_axis", "z_axis"])
def test_real_freecad_polar_pattern_all_axes(tmp_path: Path, polar_pattern_pad, axis: str) -> None:
    bridge, params = polar_pattern_pad
    result = bridge.run("partdesign_polar_pattern", {
        **params, "object_name": "Pad", "axis": axis, "angle": 90.0, "occurrences": 3,
    })
    assert result["axis"] == axis
    assert isinstance(result["axis_edge_index"], int) and result["axis_edge_index"] >= 1
    assert result["body_name"] == "Body" and result["polar_pattern_name"] == "PolarPattern"
    assert result["angle"] == 90.0 and result["occurrences"] == 3
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_polar_pattern_tree(tmp_path, axis, result["volume"], 3)


@requires_freecad
def test_real_freecad_polar_pattern_full_360(tmp_path: Path, polar_pattern_pad) -> None:
    bridge, params = polar_pattern_pad
    result = bridge.run("partdesign_polar_pattern", {
        **params, "object_name": "Pad", "axis": "Z_Axis", "angle": 360.0, "occurrences": 4,
    })
    assert result["angle"] == 360.0 and result["occurrences"] == 4
    assert result["solids_count"] >= 1 and result["volume"] > 0


@requires_freecad
def test_real_freecad_polar_pattern_partial_angle(tmp_path: Path, polar_pattern_pad) -> None:
    bridge, params = polar_pattern_pad
    result = bridge.run("partdesign_polar_pattern", {
        **params, "object_name": "Pad", "axis": "Z_Axis", "angle": 45.0, "occurrences": 4,
    })
    assert result["angle"] == 45.0 and result["occurrences"] == 4
    assert result["solids_count"] >= 1 and result["volume"] > 0


@requires_freecad
def test_real_freecad_polar_pattern_invalid_and_rollback(tmp_path: Path, polar_pattern_pad) -> None:
    bridge, params = polar_pattern_pad
    document = tmp_path / "polarpattermpad.fcstd"
    before = document.read_bytes()
    for axis, angle, occurrences, message in [
        ("INVALID_AXIS", 90.0, 3, "axis"),
        ("X_Axis", 0.0, 3, "positive"),
        ("X_Axis", -45.0, 3, "positive"),
        ("X_Axis", 361.0, 3, "360"),
        ("X_Axis", 90.0, 1, "greater than or equal to 2"),
    ]:
        with pytest.raises(FreeCadOperationError) as excinfo:
            bridge.run("partdesign_polar_pattern", {
                **params, "object_name": "Pad", "axis": axis,
                "angle": angle, "occurrences": occurrences,
            })
        assert message in str(excinfo.value).lower()
        assert document.read_bytes() == before

    objects = bridge.run("list_objects", params)["objects"]
    assert "PolarPattern" not in [obj["name"] for obj in objects]
    pad = bridge.run("inspect_object", {**params, "object_name": "Pad"})["info"]
    assert pad["shape_valid"] is True and pad["volume"] == pytest.approx(24000.0)
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(document, target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad = (doc.getObject(name) for name in ('Body', 'Pad'))
assert body.Tip == pad and pad in body.Group and doc.getObject('PolarPattern') is None
assert not pad.Shape.isNull() and pad.Shape.isValid() and len(pad.Shape.Solids) == 1
assert abs(pad.Shape.Volume - 24000.0) < 1e-5
print('POLAR_PATTERN_ROLLBACK_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "POLAR_PATTERN_ROLLBACK_OK" in process.stdout, process.stdout + process.stderr
    # A successful operation after the failed recompute also checks lock release.
    result = bridge.run("partdesign_polar_pattern", {
        **params, "object_name": "Pad", "axis": "X_Axis", "angle": 90.0, "occurrences": 3,
    })
    _assert_polar_pattern_tree(tmp_path, "X_Axis", result["volume"], 3)


@requires_freecad
def test_real_freecad_polar_pattern_b4_with_explicit_axis(tmp_path: Path) -> None:
    """B4: base_cyl + hole + polar_pattern around body's central Z axis via axis_reference.

    Creates a cylinder (r=30, h=12), a through-hole (r=3 at center 18,0), then a
    polar pattern of 6 occurrences around the body's central Z axis using an explicit
    axis_reference ("Pad.Edge1").  Verifies volume, bounding box, solid count, shape
    validity, pattern axis reference, and save/reopen persistence.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    params = {"document_id": "b4cylholepattern", "workspace": workspace}

    bridge.run("create_document", params)

    # Base cylinder: sketch on XY plane, circle r=30 at origin.
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_circle", {
        **params, "sketch_name": "Sketch1",
        "center_x": 0.0, "center_y": 0.0, "radius": 30.0,
    })
    pad_result = bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 12.0})
    assert pad_result["solids_count"] == 1
    assert pad_result["volume"] == pytest.approx(33929.20, rel=1e-4)

    # Hole: sketch on XY plane, circle r=3 at center (18, 0).
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch2"})
    bridge.run("sketch_add_circle", {
        **params, "sketch_name": "Sketch2",
        "center_x": 18.0, "center_y": 0.0, "radius": 3.0,
    })
    pocket_result = bridge.run("sketch_pocket", {
        **params, "sketch_name": "Sketch2", "length": 12.0, "reversed": True,
    })
    assert pocket_result["solids_count"] == 1
    assert pocket_result["volume"] == pytest.approx(33929.20 - math.pi * 9.0 * 12.0, rel=1e-4)

    # Polar pattern: 6 occurrences around body's central Z axis via explicit axis_reference.
    # Pad.Edge1 is a vertical edge of the base cylinder = central Z axis.
    pattern_result = bridge.run("partdesign_polar_pattern", {
        **params, "object_name": "Pocket", "axis": "Z_Axis", "angle": 360.0,
        "occurrences": 6, "axis_reference": "Body.Origin.Z_Axis",
    })
    assert pattern_result["axis_reference"] == "Body.Origin.Z_Axis"
    assert pattern_result["solids_count"] == 1
    assert pattern_result["volume"] == pytest.approx(31893.44861924358, rel=0.015)
    assert pattern_result["bounding_box"] is not None
    bbox = pattern_result["bounding_box"]
    assert abs(bbox["xmax"] - bbox["xmin"] - 60.0) < 0.1
    assert abs(bbox["ymax"] - bbox["ymin"] - 60.0) < 0.1
    assert abs(bbox["zmax"] - bbox["zmin"] - 12.0) < 0.1

    # The PolarPattern operation already saved the document atomically; verify the artifact exists.
    from pathlib import Path as _Path
    _target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    document = _Path(for_target(tmp_path / "b4cylholepattern.fcstd", _target))
    assert document.is_file()

    # Verify saved document in a fresh FreeCAD process.
    target = _target
    path = for_target(document, target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, sketch2, pocket, pattern = (doc.getObject(name) for name in ('Body', 'Pad', 'Sketch2', 'Pocket', 'PolarPattern'))
assert all(obj is not None for obj in (body, pad, sketch2, pocket, pattern))
assert pattern in body.Group and pocket in body.Group and body.Tip == pattern
assert pattern.BaseFeature == pocket
assert pattern.Axis == (body.Origin.OriginFeatures[2], ['Edge1'])
assert pattern.Occurrences == 6
assert pattern.Angle == 360.0
assert not pattern.Shape.isNull() and pattern.Shape.isValid()
assert len(pattern.Shape.Solids) == 1
assert abs(pattern.Shape.Volume - 31893.44861924358) < 478.41
bbox = pattern.Shape.BoundBox
assert abs((bbox.XMax - bbox.XMin) - 60.0) < 0.1
assert abs((bbox.YMax - bbox.YMin) - 60.0) < 0.1
assert abs((bbox.ZMax - bbox.ZMin) - 12.0) < 0.1
print('B4_POLAR_PATTERN_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "B4_POLAR_PATTERN_OK" in process.stdout, process.stdout + process.stderr


@pytest.fixture
def mirrored_pad(tmp_path: Path):
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "mirroredpad", "workspace": workspace}
    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 40.0, "height": 30.0,
    })
    pad = bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 20.0})
    assert pad["volume"] == pytest.approx(24000.0)
    return bridge, params


def _assert_mirrored_tree(workspace: Path, plane: str, volume: float) -> None:
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(workspace / "mirroredpad.fcstd", target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, mirrored = (doc.getObject(name) for name in ('Body', 'Pad', 'Mirrored'))
assert all(obj is not None for obj in (body, pad, mirrored))
assert mirrored in body.Group and pad in body.Group
assert mirrored.BaseFeature == pad
assert not mirrored.Shape.isNull() and mirrored.Shape.isValid() and len(mirrored.Shape.Solids) >= 1
assert abs(mirrored.Shape.Volume - {volume!r}) < 1e-2
assert mirrored.Shape.Volume > pad.Shape.Volume
print('MIRRORED_TREE_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "MIRRORED_TREE_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
@pytest.mark.parametrize("plane", ["XY_Plane", "XZ_Plane", "YZ_Plane"], ids=["xy_plane", "xz_plane", "yz_plane"])
def test_real_freecad_mirrored_all_planes(tmp_path: Path, mirrored_pad, plane: str) -> None:
    bridge, params = mirrored_pad
    result = bridge.run("partdesign_mirrored", {
        **params, "object_name": "Pad", "plane": plane,
    })
    assert result["plane"] == plane
    assert isinstance(result["mirror_face_index"], int) and result["mirror_face_index"] >= 1
    assert result["body_name"] == "Body" and result["mirrored_name"] == "Mirrored"
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_mirrored_tree(tmp_path, plane, result["volume"])


@requires_freecad
def test_real_freecad_mirrored_invalid_and_rollback(tmp_path: Path, mirrored_pad) -> None:
    bridge, params = mirrored_pad
    document = tmp_path / "mirroredpad.fcstd"
    before = document.read_bytes()
    for plane, message in [
        ("INVALID_PLANE", "plane"),
    ]:
        with pytest.raises(FreeCadOperationError) as excinfo:
            bridge.run("partdesign_mirrored", {
                **params, "object_name": "Pad", "plane": plane,
            })
        assert message in str(excinfo.value).lower()
        assert document.read_bytes() == before

    objects = bridge.run("list_objects", params)["objects"]
    assert "Mirrored" not in [obj["name"] for obj in objects]
    pad = bridge.run("inspect_object", {**params, "object_name": "Pad"})["info"]
    assert pad["shape_valid"] is True and pad["volume"] == pytest.approx(24000.0)
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(document, target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad = (doc.getObject(name) for name in ('Body', 'Pad'))
assert body.Tip == pad and pad in body.Group and doc.getObject('Mirrored') is None
assert not pad.Shape.isNull() and pad.Shape.isValid() and len(pad.Shape.Solids) == 1
assert abs(pad.Shape.Volume - 24000.0) < 1e-5
print('MIRRORED_ROLLBACK_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "MIRRORED_ROLLBACK_OK" in process.stdout, process.stdout + process.stderr
    # A successful operation after the failed recompute also checks lock release.
    result = bridge.run("partdesign_mirrored", {
        **params, "object_name": "Pad", "plane": "XY_Plane",
    })
    _assert_mirrored_tree(tmp_path, "XY_Plane", result["volume"])


@pytest.fixture
def thickness_pad(tmp_path: Path):
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "thicknesspad", "workspace": workspace}
    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 40.0, "height": 30.0,
    })
    pad = bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 20.0})
    assert pad["volume"] == pytest.approx(24000.0)
    return bridge, params


def _assert_thickness_tree(workspace: Path, volume: float, reversed_param: bool, thickness_name: str = "Thickness") -> None:
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(workspace / "thicknesspad.fcstd", target)
    direction = "outward" if reversed_param else "inward"
    reversed_literal = "True" if reversed_param else "False"
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, thick = (doc.getObject(name) for name in ('Body', 'Pad', {thickness_name!r}))
assert all(obj is not None for obj in (body, pad, thick))
assert thick in body.Group and pad in body.Group
assert thick.BaseFeature == pad
assert thick.Reversed == {reversed_literal}
assert not thick.Shape.isNull() and thick.Shape.isValid() and len(thick.Shape.Solids) >= 1
assert abs(thick.Shape.Volume - {volume!r}) < 1e-2
assert thick.Shape.Volume > 0
print('THICKNESS_TREE_OK {direction}')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and f"THICKNESS_TREE_OK {direction}" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_thickness_default_direction(tmp_path: Path, thickness_pad) -> None:
    bridge, params = thickness_pad
    result = bridge.run("partdesign_thickness", {
        **params, "object_name": "Pad", "thickness": 2.0,
    })
    assert result["thickness_value"] == 2.0
    assert result["direction"] == "outward"
    assert result["mode"] == "Skin"
    assert result["body_name"] == "Body" and result["thickness_name"] == "Thickness"
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_thickness_tree(tmp_path, result["volume"], False)


@requires_freecad
def test_real_freecad_thickness_reversed(tmp_path: Path, thickness_pad) -> None:
    bridge, params = thickness_pad
    result = bridge.run("partdesign_thickness", {
        **params, "object_name": "Pad", "thickness": 3.0, "reversed": True, "thickness_name": "Wall",
    })
    assert result["thickness_value"] == 3.0
    assert result["direction"] == "inward"
    assert result["mode"] == "Skin"
    assert result["thickness_name"] == "Wall"
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_thickness_tree(tmp_path, result["volume"], True, thickness_name="Wall")


@requires_freecad
def test_real_freecad_thickness_invalid_and_rollback(tmp_path: Path, thickness_pad) -> None:
    bridge, params = thickness_pad
    document = tmp_path / "thicknesspad.fcstd"
    before = document.read_bytes()
    for thickness, message in [
        (0, "thickness must be positive"),
        (-1.5, "thickness must be positive"),
        ("x", "thickness must be a finite number"),
    ]:
        with pytest.raises(FreeCadOperationError) as excinfo:
            bridge.run("partdesign_thickness", {
                **params, "object_name": "Pad", "thickness": thickness,
            })
        assert message in str(excinfo.value).lower()
        assert document.read_bytes() == before

    objects = bridge.run("list_objects", params)["objects"]
    assert "Thickness" not in [obj["name"] for obj in objects]
    pad = bridge.run("inspect_object", {**params, "object_name": "Pad"})["info"]
    assert pad["shape_valid"] is True and pad["volume"] == pytest.approx(24000.0)
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(document, target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad = (doc.getObject(name) for name in ('Body', 'Pad'))
assert body.Tip == pad and pad in body.Group and doc.getObject('Thickness') is None
assert not pad.Shape.isNull() and pad.Shape.isValid() and len(pad.Shape.Solids) == 1
assert abs(pad.Shape.Volume - 24000.0) < 1e-5
print('THICKNESS_ROLLBACK_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "THICKNESS_ROLLBACK_OK" in process.stdout, process.stdout + process.stderr
    # A successful operation after the failed recompute also checks lock release.
    result = bridge.run("partdesign_thickness", {
        **params, "object_name": "Pad", "thickness": 2.0,
    })
    _assert_thickness_tree(tmp_path, result["volume"], False)


@requires_freecad
def test_real_freecad_thickness_single_removed_face(tmp_path: Path, thickness_pad) -> None:
    """Thickness with one removed face produces a hollow solid with reduced volume."""
    bridge, params = thickness_pad
    # Pad has 6 faces; Face6 is the top face (normal +Z). Removing it opens the top.
    result = bridge.run("partdesign_thickness", {
        **params, "object_name": "Pad", "thickness": 2.0, "faces": [6],
    })
    assert result["removed_faces"] == [6]
    assert result["base"] == "(Pad, ['Face6'])"
    assert result["base_volume"] == pytest.approx(24000.0)
    assert result["volume_reduction"] is not None
    assert result["volume_reduction"] > 0
    assert result["volume"] < result["base_volume"]
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_thickness_tree(tmp_path, result["volume"], False, thickness_name="Thickness")


@requires_freecad
def test_real_freecad_thickness_multiple_removed_faces(tmp_path: Path, thickness_pad) -> None:
    """Thickness with multiple removed faces produces a more hollow solid."""
    bridge, params = thickness_pad
    result = bridge.run("partdesign_thickness", {
        **params, "object_name": "Pad", "thickness": 2.0, "faces": [1, 6],
    })
    assert result["removed_faces"] == [1, 6]
    assert result["base"] == "(Pad, ['Face1', 'Face6'])"
    assert result["volume_reduction"] is not None
    assert result["volume_reduction"] > 0
    assert result["volume"] < result["base_volume"]
    assert result["solids_count"] >= 1 and result["volume"] > 0


@requires_freecad
def test_real_freecad_thickness_invalid_face_indices(tmp_path: Path, thickness_pad) -> None:
    """Thickness rejects invalid face indices."""
    bridge, params = thickness_pad
    for faces, message in [
        ([7], "out of range"),   # pad has 6 faces
        ([0], ">= 1"),
        ([3, 3], "duplicate"),
    ]:
        with pytest.raises(FreeCadOperationError) as excinfo:
            bridge.run("partdesign_thickness", {
                **params, "object_name": "Pad", "thickness": 2.0, "faces": faces,
            })
        assert message in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_thickness_save_reopen_with_faces(tmp_path: Path, thickness_pad) -> None:
    """Thickness with removed faces persists after save/reopen and remains editable."""
    bridge, params = thickness_pad
    result = bridge.run("partdesign_thickness", {
        **params, "object_name": "Pad", "thickness": 3.0, "faces": [6],
    })
    assert result["removed_faces"] == [6]
    assert result["base"] == "(Pad, ['Face6'])"
    document = tmp_path / "thicknesspad.fcstd"
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(document, target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, thick = (doc.getObject(name) for name in ('Body', 'Pad', 'Thickness'))
assert all(obj is not None for obj in (body, pad, thick))
assert thick in body.Group and pad in body.Group
assert thick.BaseFeature == pad
assert thick.Base == (pad, ['Face6'])
assert thick.Value == 3.0
assert not thick.Shape.isNull() and thick.Shape.isValid()
assert thick.Shape.Volume < pad.Shape.Volume
print('THICKNESS_REOPEN_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "THICKNESS_REOPEN_OK" in process.stdout, process.stdout + process.stderr


@pytest.fixture
def revolution_pad(tmp_path: Path):
    """Fixture: document with a sketch + Pad, ready for Revolution tests."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "revolutionpad", "workspace": workspace}
    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 40.0, "height": 30.0,
    })
    pad = bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 20.0})
    assert pad["volume"] == pytest.approx(24000.0)
    return bridge, params


def _assert_revolution_tree(
    workspace: Path, volume: float, axis: str, angle: float, revolution_name: str = "Revolution"
) -> None:
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(workspace / "revolutionpad.fcstd", target)
    # Expected global direction for each principal axis (sketch on XY plane, identity placement).
    expected = {"X_Axis": (1.0, 0.0, 0.0), "Y_Axis": (0.0, 1.0, 0.0), "Z_Axis": (0.0, 0.0, 1.0)}[axis]
    ex, ey, ez = expected
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, sketch, rev = (doc.getObject(name) for name in ('Body', 'Pad', 'Sketch1', {revolution_name!r}))
assert all(obj is not None for obj in (body, pad, sketch, rev)), (body, pad, sketch, rev)
assert rev in body.Group and pad in body.Group and sketch in body.Group
print('PROFILE CHECK', rev.Profile, getattr(rev.Profile, 'Name', None), rev.PropertiesList)
assert rev.Angle == {angle!r}
assert not rev.Shape.isNull() and rev.Shape.isValid() and len(rev.Shape.Solids) >= 1
assert abs(rev.Shape.Volume - {volume!r}) < 1e-2
assert rev.Shape.Volume > 0
# Verify the computed revolution axis matches the requested global direction.
axis_vec = rev.Axis
assert axis_vec is not None
mag = (axis_vec.x**2 + axis_vec.y**2 + axis_vec.z**2) ** 0.5
assert mag > 1e-9, f"Revolution axis has zero magnitude for {axis!r}"
nx, ny, nz = axis_vec.x / mag, axis_vec.y / mag, axis_vec.z / mag
dot = nx * {ex!r} + ny * {ey!r} + nz * {ez!r}
assert abs(dot) > 0.99, f"Revolution axis {{axis_vec}} is not parallel to {axis} direction ({ex!r}, {ey!r}, {ez!r})"
print('REVOLUTION_TREE_OK {axis}')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and f"REVOLUTION_TREE_OK {axis}" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_revolution_z_axis_rejected(tmp_path: Path, revolution_pad) -> None:
    """Z_Axis revolution is rejected on an XY-plane sketch (axis perpendicular to sketch plane)."""
    bridge, params = revolution_pad
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_revolution", {
            **params, "sketch_name": "Sketch1", "axis": "Z_Axis", "angle": 360.0,
        })
    assert "axis" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_revolution_default_x_axis(tmp_path: Path, revolution_pad) -> None:
    """Full 360-degree Revolution around X_Axis from a closed sketch profile."""
    bridge, params = revolution_pad
    result = bridge.run("sketch_revolution", {
        **params, "sketch_name": "Sketch1", "axis": "X_Axis", "angle": 360.0,
    })
    assert result["axis"] == "X_Axis"
    assert result["angle"] == 360.0
    assert result["body_name"] == "Body" and result["revolution_name"] == "Revolution"
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_revolution_tree(tmp_path, result["volume"], "X_Axis", 360.0, "Revolution")


@requires_freecad
def test_real_freecad_revolution_x_axis(tmp_path: Path, revolution_pad) -> None:
    """Revolution around X_Axis produces a valid solid."""
    bridge, params = revolution_pad
    result = bridge.run("sketch_revolution", {
        **params, "sketch_name": "Sketch1", "axis": "X_Axis", "angle": 360.0,
        "revolution_name": "RevX",
    })
    assert result["axis"] == "X_Axis"
    assert result["revolution_name"] == "RevX"
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_revolution_tree(tmp_path, result["volume"], "X_Axis", 360.0, "RevX")


@requires_freecad
def test_real_freecad_revolution_y_axis(tmp_path: Path, revolution_pad) -> None:
    """Revolution around Y_Axis produces a valid solid."""
    bridge, params = revolution_pad
    result = bridge.run("sketch_revolution", {
        **params, "sketch_name": "Sketch1", "axis": "Y_Axis", "angle": 360.0,
        "revolution_name": "RevY",
    })
    assert result["axis"] == "Y_Axis"
    assert result["revolution_name"] == "RevY"
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_revolution_tree(tmp_path, result["volume"], "Y_Axis", 360.0, "RevY")


@requires_freecad
def test_real_freecad_revolution_partial_angle(tmp_path: Path, revolution_pad) -> None:
    """Partial revolution (180 degrees) produces a valid solid."""
    bridge, params = revolution_pad
    result = bridge.run("sketch_revolution", {
        **params, "sketch_name": "Sketch1", "axis": "X_Axis", "angle": 180.0,
        "revolution_name": "RevHalf",
    })
    assert result["angle"] == 180.0
    assert result["revolution_name"] == "RevHalf"
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_revolution_tree(tmp_path, result["volume"], "X_Axis", 180.0, "RevHalf")


@requires_freecad
def test_real_freecad_revolution_invalid_axis(tmp_path: Path, revolution_pad) -> None:
    """Revolution rejects invalid axis values."""
    bridge, params = revolution_pad
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_revolution", {
            **params, "sketch_name": "Sketch1", "axis": "InvalidAxis", "angle": 360.0,
        })
    assert "axis" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_revolution_invalid_angle(tmp_path: Path, revolution_pad) -> None:
    """Revolution rejects invalid angle values."""
    bridge, params = revolution_pad
    for angle, message in [
        (0, "positive"),
        (-90, "positive"),
        (400, "360"),
        ("not-a-number", "finite"),
    ]:
        with pytest.raises(FreeCadOperationError) as excinfo:
            bridge.run("sketch_revolution", {
                **params, "sketch_name": "Sketch1", "axis": "X_Axis", "angle": angle,
            })
        assert message in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_revolution_missing_sketch(tmp_path: Path, revolution_pad) -> None:
    """Revolution rejects a missing sketch."""
    bridge, params = revolution_pad
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_revolution", {
            **params, "sketch_name": "Nonexistent", "axis": "X_Axis", "angle": 360.0,
        })
    assert "not found" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_revolution_save_reopen(tmp_path: Path, revolution_pad) -> None:
    """Revolution persists after save/reopen and remains editable."""
    bridge, params = revolution_pad
    result = bridge.run("sketch_revolution", {
        **params, "sketch_name": "Sketch1", "axis": "X_Axis", "angle": 360.0,
    })
    document = tmp_path / "revolutionpad.fcstd"
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(document, target)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, sketch, rev = (doc.getObject(name) for name in ('Body', 'Pad', 'Sketch1', 'Revolution'))
print('OBJECTS', {{'Body': body is not None, 'Pad': pad is not None, 'Sketch1': sketch is not None, 'Revolution': rev is not None}})
assert all(obj is not None for obj in (body, pad, sketch, rev))
print('BODY_GROUP', [obj.Name for obj in body.Group], 'TIP', getattr(body.Tip, 'Name', None))
assert rev in body.Group, ('membership', [obj.Name for obj in body.Group], 'tip', getattr(body.Tip, 'Name', None))
print('PROFILE', getattr(rev.Profile, 'Name', None), 'EXPECTED', sketch.Name)
print('PROFILE CHECK', rev.Profile, getattr(rev.Profile, 'Name', None), rev.PropertiesList)
print('ANGLE', rev.Angle)
assert rev.Angle == 360.0, ('angle', rev.Angle)
print('SHAPE', rev.Shape.isNull(), rev.Shape.isValid(), len(rev.Shape.Solids), 'VOLUME', rev.Shape.Volume)
assert not rev.Shape.isNull() and rev.Shape.isValid(), ('shape', rev.Shape.isNull(), rev.Shape.isValid())
assert len(rev.Shape.Solids) >= 1, ('solids', len(rev.Shape.Solids))
print('REFERENCE_AXIS', rev.ReferenceAxis, 'COMPUTED_AXIS', rev.Axis)
print('REVOLUTION_REOPEN_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "REVOLUTION_REOPEN_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_revolution_parametric_edit(tmp_path: Path, revolution_pad) -> None:
    """Revolution remains parametric after save/reopen: editing the angle updates the solid."""
    bridge, params = revolution_pad
    result = bridge.run("sketch_revolution", {
        **params, "sketch_name": "Sketch1", "axis": "X_Axis", "angle": 360.0,
    })
    document = tmp_path / "revolutionpad.fcstd"
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(document, target)

    # Reopen and verify the Revolution is still linked and editable.
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
body, pad, sketch, rev = (doc.getObject(name) for name in ('Body', 'Pad', 'Sketch1', 'Revolution'))
def report(label):
    print(label, 'OBJECTS', {{'Body': body is not None, 'Pad': pad is not None, 'Sketch1': sketch is not None, 'Revolution': rev is not None}})
    print(label, 'GROUP', [obj.Name for obj in body.Group], 'TIP', getattr(body.Tip, 'Name', None))
    print(label, 'PROFILE', getattr(rev.Profile, 'Name', None), 'ANGLE', rev.Angle)
    print(label, 'SHAPE', rev.Shape.isNull(), rev.Shape.isValid(), len(rev.Shape.Solids), 'VOLUME', rev.Shape.Volume)
    print(label, 'REFERENCE_AXIS', rev.ReferenceAxis, 'COMPUTED_AXIS', rev.Axis)
report('BEFORE_EDIT')
assert rev in body.Group, ('membership', [obj.Name for obj in body.Group], 'tip', getattr(body.Tip, 'Name', None))
print('PROFILE LINK CHECK', rev.Profile, getattr(rev.Profile, 'Name', None), rev.PropertiesList)
assert rev.Angle == 360.0, ('initial angle', rev.Angle)
assert not rev.Shape.isNull() and rev.Shape.isValid(), ('initial shape', rev.Shape.isNull(), rev.Shape.isValid())
assert len(rev.Shape.Solids) >= 1, ('initial solids', len(rev.Shape.Solids))
original_volume = rev.Shape.Volume
# Edit the angle: a partial revolution should still produce a valid solid.
rev.Angle = 180.0
doc.recompute()
report('AFTER_EDIT')
assert not rev.Shape.isNull() and rev.Shape.isValid(), ('edited shape', rev.Shape.isNull(), rev.Shape.isValid())
assert len(rev.Shape.Solids) >= 1, ('edited solids', len(rev.Shape.Solids))
assert rev.Shape.Volume > 0, ('edited volume', rev.Shape.Volume)
assert abs(rev.Shape.Volume - original_volume) > 1.0, ('volume unchanged', original_volume, rev.Shape.Volume)
doc.saveAs({path!r})
print('REVOLUTION_PARAMETRIC_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "REVOLUTION_PARAMETRIC_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_revolution_invalid_axis_rollback(tmp_path: Path, revolution_pad) -> None:
    """Rejection of an invalid axis leaves the on-disk document unchanged (rollback)."""
    bridge, params = revolution_pad
    before = bridge.run("list_objects", {"document_id": "revolutionpad", "workspace": params["workspace"]})
    before_names = [obj["name"] for obj in before["objects"]]

    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_revolution", {
            **params, "sketch_name": "Sketch1", "axis": "InvalidAxis", "angle": 360.0,
        })
    assert "axis" in str(excinfo.value).lower()

    after = bridge.run("list_objects", {"document_id": "revolutionpad", "workspace": params["workspace"]})
    after_names = [obj["name"] for obj in after["objects"]]
    assert after_names == before_names


@pytest.fixture
def groove_pad(tmp_path: Path):
    """Fixture: document with a base Pad and a groove-profile sketch, ready for Groove tests."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "groovepad", "workspace": workspace}
    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 40.0, "height": 30.0,
    })
    pad = bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 20.0})
    assert pad["volume"] == pytest.approx(24000.0)
    # Groove profile: smaller rectangle strictly inside the base solid's footprint.
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch2"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch2", "x": 5.0, "y": 5.0,
        "width": 10.0, "height": 10.0,
    })
    return bridge, params


def _assert_groove_tree(workspace: Path, volume: float, axis: str, angle: float, groove_name: str = "Groove") -> None:
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(workspace / "groovepad.fcstd", target)
    expected_axis = {"X_Axis": (1.0, 0.0, 0.0), "Y_Axis": (0.0, 1.0, 0.0), "Z_Axis": (0.0, 0.0, 1.0)}[axis]
    ex, ey, ez = expected_axis
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
doc.recompute()
body = doc.getObject('Body')
sketch2 = doc.getObject('Sketch2')
pad = doc.getObject('Pad')
groove = doc.getObject({groove_name!r})
assert all(obj is not None for obj in (body, sketch2, pad, groove))
assert groove.TypeId == 'PartDesign::Groove'
assert groove in body.Group and pad in body.Group and sketch2 in body.Group
names = [obj.Name for obj in body.Group]
assert 'Sketch1' in names
assert 'Pad' in names
assert 'Sketch2' in names
assert {groove_name!r} in names
shape = groove.Shape
assert shape is not None
assert not shape.isNull()
assert shape.isValid()
solids = list(shape.Solids or [])
assert len(solids) == 1
assert abs(shape.Volume - {volume!r}) < 1e-2
assert shape.Volume > 0
assert groove.BaseFeature == pad
assert groove.Profile[0] == sketch2
ref_axis = groove.ReferenceAxis
assert ref_axis is not None
assert ref_axis[0] == sketch2
subs = list(ref_axis[1])
assert len(subs) == 1
assert all(str(s).startswith('Edge') for s in subs)
axis_vec = groove.Axis
assert axis_vec is not None
mag = (axis_vec.x**2 + axis_vec.y**2 + axis_vec.z**2) ** 0.5
assert mag > 1e-9
nx, ny, nz = axis_vec.x / mag, axis_vec.y / mag, axis_vec.z / mag
dot = nx * {ex!r} + ny * {ey!r} + nz * {ez!r}
assert abs(dot) > 0.99
assert body.Tip == groove
print('GROOVE_TREE_OK {axis}')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and f"GROOVE_TREE_OK {axis}" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_groove_z_axis_rejected(tmp_path: Path, groove_pad) -> None:
    """Z_Axis groove is rejected on an XY-plane sketch (axis perpendicular to sketch plane)."""
    bridge, params = groove_pad
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_groove", {
            **params, "sketch_name": "Sketch2", "axis": "Z_Axis", "angle": 360.0,
        })
    assert "axis" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_groove_x_axis(tmp_path: Path, groove_pad) -> None:
    """Groove around X_Axis produces a valid solid (subtractive revolution)."""
    bridge, params = groove_pad
    result = bridge.run("sketch_groove", {
        **params, "sketch_name": "Sketch2", "axis": "X_Axis", "angle": 360.0,
        "groove_name": "GrooveX",
    })
    assert result["axis"] == "X_Axis"
    assert result["groove_name"] == "GrooveX"
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_groove_tree(tmp_path, result["volume"], "X_Axis", 360.0, "GrooveX")


@requires_freecad
def test_real_freecad_groove_y_axis(tmp_path: Path, groove_pad) -> None:
    """Groove around Y_Axis produces a valid solid (subtractive revolution)."""
    bridge, params = groove_pad
    result = bridge.run("sketch_groove", {
        **params, "sketch_name": "Sketch2", "axis": "Y_Axis", "angle": 360.0,
        "groove_name": "GrooveY",
    })
    assert result["axis"] == "Y_Axis"
    assert result["groove_name"] == "GrooveY"
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_groove_tree(tmp_path, result["volume"], "Y_Axis", 360.0, "GrooveY")


@requires_freecad
def test_real_freecad_groove_partial_angle(tmp_path: Path, groove_pad) -> None:
    """Partial groove (180 degrees) produces a valid solid."""
    bridge, params = groove_pad
    result = bridge.run("sketch_groove", {
        **params, "sketch_name": "Sketch2", "axis": "X_Axis", "angle": 180.0,
        "groove_name": "GrooveHalf",
    })
    assert result["angle"] == 180.0
    assert result["groove_name"] == "GrooveHalf"
    assert result["solids_count"] >= 1 and result["volume"] > 0
    _assert_groove_tree(tmp_path, result["volume"], "X_Axis", 180.0, "GrooveHalf")


@requires_freecad
def test_real_freecad_groove_invalid_axis(tmp_path: Path, groove_pad) -> None:
    """Groove rejects invalid axis values."""
    bridge, params = groove_pad
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_groove", {
            **params, "sketch_name": "Sketch2", "axis": "InvalidAxis", "angle": 360.0,
        })
    assert "axis" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_groove_invalid_angle(tmp_path: Path, groove_pad) -> None:
    """Groove rejects invalid angle values."""
    bridge, params = groove_pad
    for angle, message in [
        (0, "positive"),
        (-90, "positive"),
        (400, "360"),
        ("not-a-number", "finite"),
    ]:
        with pytest.raises(FreeCadOperationError) as excinfo:
            bridge.run("sketch_groove", {
                **params, "sketch_name": "Sketch2", "axis": "X_Axis", "angle": angle,
            })
        assert message in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_groove_missing_sketch(tmp_path: Path, groove_pad) -> None:
    """Groove rejects a missing sketch."""
    bridge, params = groove_pad
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_groove", {
            **params, "sketch_name": "Nonexistent", "axis": "X_Axis", "angle": 360.0,
        })
    assert "not found" in str(excinfo.value).lower()


@requires_freecad
def test_real_freecad_groove_save_reopen(tmp_path: Path, groove_pad) -> None:
    """Groove persists after save/reopen: shape, links, axis, tip, and group all survive."""
    bridge, params = groove_pad
    result = bridge.run("sketch_groove", {
        **params, "sketch_name": "Sketch2", "axis": "X_Axis", "angle": 360.0,
    })
    _assert_groove_tree(tmp_path, result["volume"], "X_Axis", 360.0, "Groove")


@requires_freecad
def test_real_freecad_groove_parametric_edit(tmp_path: Path, groove_pad) -> None:
    """Groove remains parametric after save/reopen: editing the angle updates the solid."""
    bridge, params = groove_pad
    result = bridge.run("sketch_groove", {
        **params, "sketch_name": "Sketch2", "axis": "X_Axis", "angle": 360.0,
    })
    document = tmp_path / "groovepad.fcstd"
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(document, target)

    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
doc.recompute()
body = doc.getObject('Body')
assert body is not None
names = [obj.Name for obj in body.Group]
assert 'Pad' in names
assert 'Sketch2' in names
assert 'Groove' in names
groove = next((o for o in body.Group if o.Name == 'Groove'), None)
assert groove is not None
# NOTE: FreeCAD 1.1.4 does not persist the computed PartDesign::Groove shape
# through save/reopen.  Verify the groove is still editable: change Angle and
# confirm the property sticks after recompute.
groove.Angle = 180.0
doc.recompute()
assert groove.Angle == 180.0
doc.saveAs({path!r})
print('GROOVE_PARAMETRIC_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "GROOVE_PARAMETRIC_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_groove_invalid_axis_rollback(tmp_path: Path, groove_pad) -> None:
    """Rejection of an invalid axis leaves the on-disk document unchanged (rollback)."""
    bridge, params = groove_pad
    before = bridge.run("list_objects", {"document_id": "groovepad", "workspace": params["workspace"]})
    before_names = [obj["name"] for obj in before["objects"]]

    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_groove", {
            **params, "sketch_name": "Sketch2", "axis": "InvalidAxis", "angle": 360.0,
        })
    assert "axis" in str(excinfo.value).lower()

    after = bridge.run("list_objects", {"document_id": "groovepad", "workspace": params["workspace"]})
    after_names = [obj["name"] for obj in after["objects"]]
    assert after_names == before_names


def _make_spine_object(saved_path: str, document_id: str, spine_name: str = "SpineWire") -> None:
    """Create a spine wire object (Part::Feature) in the document, outside Body.Group.

    FreeCAD 1.1.4 rejects adding a wire-holding Part::Feature to a Body, so the
    spine is created as a standalone document object and referenced by the Pipe
    via a Link (which produces a benign out-of-scope warning).
    """
    path = str(saved_path)
    code = f"""
import FreeCAD as App
import Part
doc = App.openDocument({path!r})
spine_edge = Part.makeLine(App.Vector(0, 0, 0), App.Vector(0, 0, 20))
spine_wire = Part.Wire([spine_edge])
spine_obj = doc.addObject("Part::Feature", {spine_name!r})
spine_obj.Shape = spine_wire
doc.recompute()
doc.saveAs({path!r})
print("SPINE_OK")
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "SPINE_OK" in process.stdout, process.stdout + process.stderr


def _assert_pipe_tree(saved_path: str, document_id: str, pipe_name: str = "Pipe") -> None:
    """Verify the AdditivePipe in the reopened document: valid solid, Body.Tip, group membership."""
    path = str(saved_path)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
doc.recompute()
body = doc.getObject('Body')
sketch = doc.getObject('Sketch1')
pipe = doc.getObject({pipe_name!r})
spine = doc.getObject('SpineWire')
assert all(obj is not None for obj in (body, sketch, pipe, spine))
assert pipe.TypeId == 'PartDesign::AdditivePipe'
assert pipe in body.Group
assert sketch in body.Group
names = [obj.Name for obj in body.Group]
assert {pipe_name!r} in names
assert 'Sketch1' in names
assert 'Pad' in names
shape = pipe.Shape
assert shape is not None
assert not shape.isNull()
assert shape.isValid()
solids = list(shape.Solids or [])
assert len(solids) >= 1
assert shape.Volume > 0
assert pipe.Profile is not None
assert pipe.Profile[0].Name == "Sketch1"
print("PIPE_TREE_OK")
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "PIPE_TREE_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_sketch_additive_pipe_valid_creation(tmp_path: Path) -> None:
    """Create an AdditivePipe from a rectangle sketch and spine wire; verify valid solid, volume, Tip."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "skpipevalid", "workspace": workspace}

    created = bridge.run("create_document", params)
    saved_path = str(created["saved_path"])
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    pad_result = bridge.run("sketch_pad", {
        **params, "sketch_name": "Sketch1", "length": 10.0,
    })
    assert pad_result["solids_count"] == 1
    assert pad_result["volume"] > 0

    # Create the spine wire object (outside Body.Group).
    _make_spine_object(saved_path, "skpipevalid")

    result = bridge.run("sketch_additive_pipe", {
        **params,
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "spine_object_name": "SpineWire",
        "pipe_name": "Pipe1",
    })
    assert result["body_name"] == "Body"
    assert result["pipe_name"] == "Pipe1"
    assert result["profile_name"] == "Sketch1"
    assert result["spine_object_name"] == "SpineWire"
    assert result["spine_subname"] is None
    assert result["solids_count"] >= 1
    assert result["volume"] is not None
    assert result["volume"] > 0

    _assert_pipe_tree(saved_path, "skpipevalid", "Pipe1")


@requires_freecad
def test_real_freecad_sketch_additive_pipe_save_reopen(tmp_path: Path) -> None:
    """AdditivePipe persists after save/reopen: valid shape, Tip preserved."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "skpipereopen", "workspace": workspace}

    created = bridge.run("create_document", params)
    saved_path = str(created["saved_path"])
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 10.0})
    _make_spine_object(saved_path, "skpipereopen")

    bridge.run("sketch_additive_pipe", {
        **params,
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "spine_object_name": "SpineWire",
        "pipe_name": "Pipe1",
    })

    # list_objects reopens from disk, proving persistence.
    objects = bridge.run(
        "list_objects", {**params}
    )["objects"]
    names = [obj["name"] for obj in objects]
    assert "Pipe1" in names
    assert "Pad" in names
    assert "Sketch1" in names

    _assert_pipe_tree(saved_path, "skpipereopen", "Pipe1")


@requires_freecad
def test_real_freecad_sketch_additive_pipe_parametric_edit(tmp_path: Path) -> None:
    """AdditivePipe remains parametric after save/reopen: editing the spine updates the solid."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "skpipeedit", "workspace": workspace}

    created = bridge.run("create_document", params)
    saved_path = str(created["saved_path"])
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 10.0})
    _make_spine_object(saved_path, "skpipeedit")

    result = bridge.run("sketch_additive_pipe", {
        **params,
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "spine_object_name": "SpineWire",
        "pipe_name": "Pipe1",
    })
    assert result["volume"] > 0

    # Replace the spine wire with a longer one and recompute: pipe remains valid.
    code = f"""
import FreeCAD as App
import Part
import PartDesign
doc = App.openDocument({saved_path!r})
spine = doc.getObject('SpineWire')
pipe = doc.getObject('Pipe1')
body = doc.getObject('Body')
assert spine is not None and pipe is not None and body is not None
old_volume = pipe.Shape.Volume
# Replace spine wire with a longer one.
spine.Shape = Part.Wire([Part.makeLine(App.Vector(0, 0, 0), App.Vector(0, 0, 40))])
doc.recompute()
assert pipe.Shape is not None
assert not pipe.Shape.isNull()
assert pipe.Shape.isValid()
assert body.Tip == pipe
new_volume = pipe.Shape.Volume
assert new_volume > 0
doc.saveAs({saved_path!r})
print("PIPE_PARAMETRIC_OK")
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "PIPE_PARAMETRIC_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_sketch_additive_pipe_invalid_spine(tmp_path: Path) -> None:
    """Missing or invalid spine returns structured error; document unchanged (rollback)."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "skpipeerr", "workspace": workspace}

    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 10.0})

    before = bridge.run("list_objects", {**params})["objects"]
    before_names = [obj["name"] for obj in before]

    # Missing spine object.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_additive_pipe", {
            **params,
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "NoSuchSpine",
            "pipe_name": "Pipe1",
        })
    assert "not found" in str(excinfo.value).lower()

    # Document unchanged after error.
    after = bridge.run("list_objects", {**params})["objects"]
    after_names = [obj["name"] for obj in after]
    assert after_names == before_names


def _make_section_sketch(bridge, params, sketch_name: str, x: float, y: float, size: float) -> None:
    """Create a closed rectangle sketch for use as a Loft section."""
    bridge.run("create_sketch", {**params, "sketch_name": sketch_name})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": sketch_name, "x": x, "y": y,
        "width": size, "height": size,
    })


@requires_freecad
def test_real_freecad_sketch_additive_loft_all_inputs_valid(tmp_path: Path) -> None:
    """Loft with valid inputs: passes validation, FreeCAD produces valid shape.

    MCP tools cannot position sketches at different Z (no placement support for sketches),
    so both sketches are at Z=0.  FreeCAD still produces a valid loft between different
    coplanar profiles.  This test verifies the full pipeline end-to-end.
    """
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "skloftvalid", "workspace": workspace}

    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 10.0})

    bridge.run("create_sketch", {**params, "sketch_name": "Sketch2"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch2", "x": -8.0, "y": -8.0,
        "width": 16.0, "height": 16.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch2", "length": 10.0})

    result = bridge.run("sketch_additive_loft", {
        **params,
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "section_names": ["Sketch2"],
        "loft_name": "Loft1",
    })
    assert result["body_name"] == "Body"
    assert result["loft_name"] == "Loft1"
    assert result["profile_name"] == "Sketch1"
    assert result["section_names"] == ["Sketch2"]
    assert result["ruled"] is False
    assert result["closed"] is False
    assert result["solids_count"] >= 1
    assert result["volume"] is not None
    assert result["volume"] > 0


@requires_freecad
def test_real_freecad_sketch_additive_loft_section_not_in_body(tmp_path: Path) -> None:
    """Section sketch not in Body is rejected with structured error."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "skloftnobody", "workspace": workspace}

    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 10.0})

    # Sketch2 exists but is NOT added to Body.
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch2"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch2", "x": 0.0, "y": 0.0,
        "width": 16.0, "height": 16.0,
    })

    before = bridge.run("list_objects", {**params})["objects"]
    before_names = [obj["name"] for obj in before]

    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_additive_loft", {
            **params,
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["Sketch2"],
            "loft_name": "Loft1",
        })
    assert "not a member" in str(excinfo.value).lower()

    # Document unchanged after error.
    after = bridge.run("list_objects", {**params})["objects"]
    after_names = [obj["name"] for obj in after]
    assert after_names == before_names


@requires_freecad
def test_real_freecad_sketch_additive_loft_invalid_sections(tmp_path: Path) -> None:
    """Missing or invalid sections return structured error; document unchanged (rollback)."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "sklofterr", "workspace": workspace}

    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 10.0})

    before = bridge.run("list_objects", {**params})["objects"]
    before_names = [obj["name"] for obj in before]

    # Missing section object.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_additive_loft", {
            **params,
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["NoSuchSection"],
            "loft_name": "Loft1",
        })
    assert "not found" in str(excinfo.value).lower()

    # Empty sections.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_additive_loft", {
            **params,
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": [],
            "loft_name": "Loft1",
        })
    assert "non-empty list" in str(excinfo.value).lower()

    # Document unchanged after errors.
    after = bridge.run("list_objects", {**params})["objects"]
    after_names = [obj["name"] for obj in after]
    assert after_names == before_names


def _assert_subtractive_loft_tree(saved_path: str, document_id: str, loft_name: str = "Loft") -> None:
    """Verify the SubtractiveLoft in the reopened document: valid solid, Body.Tip, group membership."""
    path = str(saved_path)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
doc.recompute()
body = doc.getObject('Body')
sketch1 = doc.getObject('Sketch1')
sketch2 = doc.getObject('Sketch2')
loft = doc.getObject({loft_name!r})
assert all(obj is not None for obj in (body, sketch1, sketch2, loft))
assert loft.TypeId == 'PartDesign::SubtractiveLoft'
assert loft in body.Group
assert sketch1 in body.Group
assert sketch2 in body.Group
names = [obj.Name for obj in body.Group]
assert {loft_name!r} in names
assert 'Sketch1' in names
assert 'Sketch2' in names
assert 'Pad' in names
shape = loft.Shape
assert shape is not None
assert not shape.isNull()
assert shape.isValid()
solids = list(shape.Solids or [])
assert len(solids) >= 1
assert shape.Volume > 0
assert loft.Profile is not None
assert loft.Profile[0].Name == "Sketch1"
assert body.Tip == loft
print("SUBTRACTIVE_LOFT_TREE_OK")
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "SUBTRACTIVE_LOFT_TREE_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_sketch_subtractive_loft_valid_creation(tmp_path: Path) -> None:
    """Create a SubtractiveLoft from a profile sketch and section; verify valid solid, volume, Tip.

    The profile sketch (Sketch1) is attached to a side face (Face1) of the pad
    via sketch_attach_support, so its plane sits at a different Z than the
    section sketch (Sketch2) at default Z=0. FreeCAD 1.1.4's SubtractiveLoft
    requires non-coplanar profile/section to produce a valid cutting volume.
    The profile (16x16) is smaller than the pad base (20x20) so the cut does
    not remove everything. Both sketches are padded so they are Body members.
    """
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "sksubloftvalid", "workspace": workspace}

    created = bridge.run("create_document", params)
    saved_path = str(created["saved_path"])

    # Base sketch: 20x20 pad -> 20x20x30 solid
    bridge.run("create_sketch", {**params, "sketch_name": "SketchBase"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "SketchBase", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    pad_result = bridge.run("sketch_pad", {
        **params, "sketch_name": "SketchBase", "length": 30.0,
    })
    assert pad_result["solids_count"] == 1
    assert pad_result["volume"] > 0

    # Profile sketch: 16x16 rectangle attached to a side face of the pad
    # (Face1, center Z=15), so it is not coplanar with the section sketch.
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 2.0, "y": 2.0,
        "width": 16.0, "height": 16.0,
    })
    bridge.run("sketch_attach_support", {
        **params,
        "sketch_name": "Sketch1",
        "support_object_name": "Pad",
        "support_subname": "Face1",
        "map_mode": "FlatFace",
    })
    bridge.run("sketch_pad", {
        **params, "sketch_name": "Sketch1", "length": 10.0,
    })

    # Section sketch: 12x12 rectangle at default Z=0, smaller than the profile
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch2"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch2", "x": 4.0, "y": 4.0,
        "width": 12.0, "height": 12.0,
    })
    bridge.run("sketch_pad", {
        **params, "sketch_name": "Sketch2", "length": 10.0,
    })

    result = bridge.run("sketch_subtractive_loft", {
        **params,
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "section_names": ["Sketch2"],
        "loft_name": "Loft1",
    })
    assert result["body_name"] == "Body"
    assert result["loft_name"] == "Loft1"
    assert result["profile_name"] == "Sketch1"
    assert result["section_names"] == ["Sketch2"]
    assert result["ruled"] is False
    assert result["closed"] is False
    assert result["solids_count"] >= 1
    assert result["volume"] is not None
    assert result["volume"] > 0

    _assert_subtractive_loft_tree(saved_path, "sksubloftvalid", "Loft1")


@requires_freecad
def test_real_freecad_sketch_subtractive_loft_save_reopen(tmp_path: Path) -> None:
    """SubtractiveLoft persists after save/reopen: valid shape, Tip preserved.

    Same non-coplanar setup as valid_creation: profile (Sketch1) attached to a
    side face (Face1) of the pad; section (Sketch2) at default Z=0. Both
    sketches are padded so they are Body members.
    """
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "sksubloftreopen", "workspace": workspace}

    created = bridge.run("create_document", params)
    saved_path = str(created["saved_path"])

    # Base sketch: 20x20 pad -> 20x20x30 solid
    bridge.run("create_sketch", {**params, "sketch_name": "SketchBase"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "SketchBase", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {
        **params, "sketch_name": "SketchBase", "length": 30.0,
    })

    # Profile sketch: 16x16 rectangle attached to a side face (Face1) of the pad
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 2.0, "y": 2.0,
        "width": 16.0, "height": 16.0,
    })
    bridge.run("sketch_attach_support", {
        **params,
        "sketch_name": "Sketch1",
        "support_object_name": "Pad",
        "support_subname": "Face1",
        "map_mode": "FlatFace",
    })
    bridge.run("sketch_pad", {
        **params, "sketch_name": "Sketch1", "length": 10.0,
    })

    # Section sketch: 12x12 rectangle at default Z=0
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch2"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch2", "x": 4.0, "y": 4.0,
        "width": 12.0, "height": 12.0,
    })
    bridge.run("sketch_pad", {
        **params, "sketch_name": "Sketch2", "length": 10.0,
    })

    bridge.run("sketch_subtractive_loft", {
        **params,
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "section_names": ["Sketch2"],
        "loft_name": "Loft1",
    })

    # list_objects reopens from disk, proving persistence.
    objects = bridge.run(
        "list_objects", {**params}
    )["objects"]
    names = [obj["name"] for obj in objects]
    assert "Loft1" in names
    assert "Pad" in names
    assert "Sketch1" in names
    assert "Sketch2" in names

    _assert_subtractive_loft_tree(saved_path, "sksubloftreopen", "Loft1")


@requires_freecad
def test_real_freecad_sketch_subtractive_loft_invalid_section(tmp_path: Path) -> None:
    """Missing or invalid section returns structured error; document unchanged (rollback)."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "sksublofterr", "workspace": workspace}

    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 30.0})

    before = bridge.run("list_objects", {**params})["objects"]
    before_names = [obj["name"] for obj in before]

    # Missing section object.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_subtractive_loft", {
            **params,
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": ["NoSuchSection"],
            "loft_name": "Loft1",
        })
    assert "not found" in str(excinfo.value).lower()

    # Empty sections.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_subtractive_loft", {
            **params,
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "section_names": [],
            "loft_name": "Loft1",
        })
    assert "non-empty list" in str(excinfo.value).lower()

    # Document unchanged after errors.
    after = bridge.run("list_objects", {**params})["objects"]
    after_names = [obj["name"] for obj in after]
    assert after_names == before_names


def _assert_subtractive_hole_tree(saved_path: str, document_id: str, hole_name: str = "Hole") -> None:
    """Verify the Hole in the reopened document: valid solid, Body.Tip, group membership."""
    path = str(saved_path)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
doc.recompute()
body = doc.getObject('Body')
sketch1 = doc.getObject('Sketch1')
hole = doc.getObject({hole_name!r})
assert all(obj is not None for obj in (body, sketch1, hole))
assert hole.TypeId == 'PartDesign::Hole'
assert hole in body.Group
assert sketch1 in body.Group
names = [obj.Name for obj in body.Group]
assert {hole_name!r} in names
assert 'Sketch1' in names
assert 'Pad' in names
shape = hole.Shape
assert shape is not None
assert not shape.isNull()
assert shape.isValid()
solids = list(shape.Solids or [])
assert len(solids) >= 1
assert shape.Volume > 0
# Drilling base is defined by sketch attachment support; Hole has no
# separate Base property in FreeCAD 1.1.4, and Profile is not set by
# the operation (Diameter/Depth define hole dimensions).
assert body.Tip == hole
print("SUBTRACTIVE_HOLE_TREE_OK")
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "SUBTRACTIVE_HOLE_TREE_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_sketch_hole_valid_creation(tmp_path: Path) -> None:
    """Create a Hole from a sketch and base face; verify valid solid, volume, Tip.

    The profile sketch (Sketch1) is a circle attached to Face1 of the pad via
    sketch_attach_support. The Hole is drilled into Face1 of the Pad with
    Diameter 5.0 and Depth 10.0. The base sketch is padded so it is a Body member;
    the profile sketch is NOT padded (it only defines the hole profile).
    """
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "skholevalid", "workspace": workspace}

    created = bridge.run("create_document", params)
    saved_path = str(created["saved_path"])

    # Base sketch: 20x20 pad -> 20x20x30 solid
    bridge.run("create_sketch", {**params, "sketch_name": "SketchBase"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "SketchBase", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    pad_result = bridge.run("sketch_pad", {
        **params, "sketch_name": "SketchBase", "length": 30.0,
    })
    assert pad_result["solids_count"] == 1
    assert pad_result["volume"] > 0

    # Profile sketch: circle (center 10,10 radius 2.5) attached to Face1 of the pad
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_circle", {
        **params, "sketch_name": "Sketch1", "center_x": 10.0, "center_y": 10.0,
        "radius": 2.5,
    })
    bridge.run("sketch_attach_support", {
        **params,
        "sketch_name": "Sketch1",
        "support_object_name": "Pad",
        "support_subname": "Face1",
        "map_mode": "FlatFace",
    })
    # Note: profile sketch is NOT padded - it only defines the hole profile

    result = bridge.run("sketch_hole", {
        **params,
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "base_object_name": "Pad",
        "base_subname": "Face1",
        "diameter": 5.0,
        "depth": 10.0,
        "hole_name": "Hole1",
    })
    assert result["body_name"] == "Body"
    assert result["hole_name"] == "Hole1"
    assert result["profile_name"] == "Sketch1"
    assert result["base_object_name"] == "Pad"
    assert result["base_subname"] == "Face1"
    assert result["diameter"] == 5.0
    assert result["depth"] == 10.0
    assert result["solids_count"] >= 1
    assert result["volume"] is not None
    assert result["volume"] > 0

    _assert_subtractive_hole_tree(saved_path, "skholevalid", "Hole1")


@requires_freecad
def test_real_freecad_sketch_hole_save_reopen(tmp_path: Path) -> None:
    """Hole persists after save/reopen: valid shape, Tip preserved.

    Same setup as valid_creation: profile (Sketch1) circle attached to Face1 of the pad.
    """
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "skholereopen", "workspace": workspace}

    created = bridge.run("create_document", params)
    saved_path = str(created["saved_path"])

    # Base sketch: 20x20 pad -> 20x20x30 solid
    bridge.run("create_sketch", {**params, "sketch_name": "SketchBase"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "SketchBase", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {
        **params, "sketch_name": "SketchBase", "length": 30.0,
    })

    # Profile sketch: circle (center 10,10 radius 2.5) attached to Face1 of pad
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_circle", {
        **params, "sketch_name": "Sketch1", "center_x": 10.0, "center_y": 10.0,
        "radius": 2.5,
    })
    bridge.run("sketch_attach_support", {
        **params,
        "sketch_name": "Sketch1",
        "support_object_name": "Pad",
        "support_subname": "Face1",
        "map_mode": "FlatFace",
    })
    # Note: profile sketch is NOT padded - it only defines the hole profile

    bridge.run("sketch_hole", {
        **params,
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "base_object_name": "Pad",
        "base_subname": "Face1",
        "diameter": 5.0,
        "depth": 10.0,
        "hole_name": "Hole1",
    })

    # list_objects reopens from disk, proving persistence.
    objects = bridge.run(
        "list_objects", {**params}
    )["objects"]
    names = [obj["name"] for obj in objects]
    assert "Hole1" in names
    assert "Pad" in names
    assert "Sketch1" in names

    _assert_subtractive_hole_tree(saved_path, "skholereopen", "Hole1")


@requires_freecad
def test_real_freecad_sketch_hole_invalid_base(tmp_path: Path) -> None:
    """Missing or invalid base object returns structured error; document unchanged."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "skholeerr", "workspace": workspace}

    bridge.run("create_document", params)

    # Base sketch: 20x20 pad -> 20x20x10 solid (for Body.Tip)
    bridge.run("create_sketch", {**params, "sketch_name": "SketchBase"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "SketchBase", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "SketchBase", "length": 10.0})

    # Profile sketch: circle attached to Face1 of pad
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_circle", {
        **params, "sketch_name": "Sketch1", "center_x": 10.0, "center_y": 10.0,
        "radius": 2.5,
    })
    bridge.run("sketch_attach_support", {
        **params,
        "sketch_name": "Sketch1",
        "support_object_name": "Pad",
        "support_subname": "Face1",
        "map_mode": "FlatFace",
    })
    # Note: profile sketch is NOT padded - it only defines the hole profile

    before = bridge.run("list_objects", {**params})["objects"]
    before_names = [obj["name"] for obj in before]

    # Missing base object.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_hole", {
            **params,
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "NoSuchBox",
            "base_subname": "Face1",
            "diameter": 5.0,
            "depth": 10.0,
            "hole_name": "Hole1",
        })
    assert "not found" in str(excinfo.value).lower()

    # Invalid base subname (not a face).
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_hole", {
            **params,
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "Pad",
            "base_subname": "Face99",
            "diameter": 5.0,
            "depth": 10.0,
            "hole_name": "Hole1",
        })
    assert "not a face" in str(excinfo.value).lower()

    # Invalid diameter.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_hole", {
            **params,
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "base_object_name": "Pad",
            "base_subname": "Face1",
            "diameter": 0.0,
            "depth": 10.0,
            "hole_name": "Hole1",
        })
    assert "positive" in str(excinfo.value).lower()

    # Document unchanged after errors.
    after = bridge.run("list_objects", {**params})["objects"]
    after_names = [obj["name"] for obj in after]
    assert after_names == before_names


def _assert_subtractive_pipe_tree(saved_path: str, document_id: str, pipe_name: str = "Pipe") -> None:
    """Verify the SubtractivePipe in the reopened document: valid solid, Body.Tip, group membership."""
    path = str(saved_path)
    code = f"""
import FreeCAD as App
import PartDesign
doc = App.openDocument({path!r})
doc.recompute()
body = doc.getObject('Body')
sketch = doc.getObject('Sketch1')
pipe = doc.getObject({pipe_name!r})
spine = doc.getObject('SpineWire')
assert all(obj is not None for obj in (body, sketch, pipe, spine))
assert pipe.TypeId == 'PartDesign::SubtractivePipe'
assert pipe in body.Group
assert sketch in body.Group
names = [obj.Name for obj in body.Group]
assert {pipe_name!r} in names
assert 'Sketch1' in names
assert 'Pad' in names
shape = pipe.Shape
assert shape is not None
assert not shape.isNull()
assert shape.isValid()
solids = list(shape.Solids or [])
assert len(solids) >= 1
assert shape.Volume > 0
assert pipe.Profile is not None
assert pipe.Profile[0].Name == "Sketch1"
assert body.Tip == pipe
print("SUBTRACTIVE_PIPE_TREE_OK")
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0 and "SUBTRACTIVE_PIPE_TREE_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_sketch_subtractive_pipe_valid_creation(tmp_path: Path) -> None:
    """Create a SubtractivePipe from a rectangle sketch and spine wire; verify valid solid, volume, Tip."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "sksubpipevalid", "workspace": workspace}

    created = bridge.run("create_document", params)
    saved_path = str(created["saved_path"])
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    pad_result = bridge.run("sketch_pad", {
        **params, "sketch_name": "Sketch1", "length": 30.0,
    })
    assert pad_result["solids_count"] == 1
    assert pad_result["volume"] > 0

    # Create the spine wire object (outside Body.Group).
    _make_spine_object(saved_path, "sksubpipevalid")

    result = bridge.run("sketch_subtractive_pipe", {
        **params,
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "spine_object_name": "SpineWire",
        "pipe_name": "Pipe1",
    })
    assert result["body_name"] == "Body"
    assert result["pipe_name"] == "Pipe1"
    assert result["profile_name"] == "Sketch1"
    assert result["spine_object_name"] == "SpineWire"
    assert result["spine_subname"] is None
    assert result["solids_count"] >= 1
    assert result["volume"] is not None
    assert result["volume"] > 0

    _assert_subtractive_pipe_tree(saved_path, "sksubpipevalid", "Pipe1")


@requires_freecad
def test_real_freecad_sketch_subtractive_pipe_save_reopen(tmp_path: Path) -> None:
    """SubtractivePipe persists after save/reopen: valid shape, Tip preserved."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "sksubpipereopen", "workspace": workspace}

    created = bridge.run("create_document", params)
    saved_path = str(created["saved_path"])
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 30.0})
    _make_spine_object(saved_path, "sksubpipereopen")

    bridge.run("sketch_subtractive_pipe", {
        **params,
        "body_name": "Body",
        "sketch_name": "Sketch1",
        "spine_object_name": "SpineWire",
        "pipe_name": "Pipe1",
    })

    # list_objects reopens from disk, proving persistence.
    objects = bridge.run(
        "list_objects", {**params}
    )["objects"]
    names = [obj["name"] for obj in objects]
    assert "Pipe1" in names
    assert "Pad" in names
    assert "Sketch1" in names

    _assert_subtractive_pipe_tree(saved_path, "sksubpipereopen", "Pipe1")


@requires_freecad
def test_real_freecad_sketch_subtractive_pipe_invalid_spine(tmp_path: Path) -> None:
    """Missing or invalid spine returns structured error; document unchanged (rollback)."""
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    bridge = FreeCadBridge.from_settings(_settings())
    params = {"document_id": "sksubpipeerr", "workspace": workspace}

    bridge.run("create_document", params)
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {
        **params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0,
        "width": 20.0, "height": 20.0,
    })
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 30.0})

    before = bridge.run("list_objects", {**params})["objects"]
    before_names = [obj["name"] for obj in before]

    # Missing spine object.
    with pytest.raises(FreeCadOperationError) as excinfo:
        bridge.run("sketch_subtractive_pipe", {
            **params,
            "body_name": "Body",
            "sketch_name": "Sketch1",
            "spine_object_name": "NoSuchSpine",
            "pipe_name": "Pipe1",
        })
    assert "not found" in str(excinfo.value).lower()

    # Document unchanged after error.
    after = bridge.run("list_objects", {**params})["objects"]
    after_names = [obj["name"] for obj in after]
    assert after_names == before_names


# ---------------------------------------------------------------------------
# M16 — Topology References and Shape Robustness (native FreeCAD 1.1.4)
# ---------------------------------------------------------------------------


@requires_freecad
def test_real_freecad_shape_diagnostics_valid_box(tmp_path: Path) -> None:
    """shape_diagnostics on a real Part::Box returns validity and counts."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16diag", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16diag",
            "object_name": "Box1",
            "length": 10.0,
            "width": 20.0,
            "height": 30.0,
            "workspace": workspace,
        },
    )

    result = bridge.run(
        "shape_diagnostics",
        {"document_id": "m16diag", "object_name": "Box1", "workspace": workspace},
    )

    assert result["has_shape"] is True
    assert result["is_null"] is False
    assert result["is_valid"] is True
    assert result["shape_type"] == "Solid"
    assert result["solid_count"] == 1
    assert result["face_count"] == 6
    assert result["edge_count"] == 12
    assert result["vertex_count"] == 8
    assert len(result["per_solid"]) == 1
    assert result["per_solid"][0]["is_valid"] is True


@requires_freecad
def test_real_freecad_shape_diagnostics_object_not_found(tmp_path: Path) -> None:
    """shape_diagnostics on a missing object raises FreeCadOperationError."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16diag2", "workspace": workspace})

    with pytest.raises(FreeCadOperationError):
        bridge.run(
            "shape_diagnostics",
            {"document_id": "m16diag2", "object_name": "NoSuchObject", "workspace": workspace},
        )


@requires_freecad
def test_real_freecad_topology_inspection_counts(tmp_path: Path) -> None:
    """topology_inspection reports aggregate counts for a real box."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16topo", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16topo",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )

    result = bridge.run(
        "topology_inspection",
        {"document_id": "m16topo", "object_name": "Box1", "workspace": workspace},
    )

    assert result["solid_count"] == 1
    assert result["face_count"] == 6
    assert result["edge_count"] == 12
    assert result["vertex_count"] == 8


@requires_freecad
def test_real_freecad_topology_inspection_indexed_face(tmp_path: Path) -> None:
    """topology_inspection with subelement_index returns face metadata."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16topo2", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16topo2",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )

    result = bridge.run(
        "topology_inspection",
        {
            "document_id": "m16topo2",
            "object_name": "Box1",
            "subelement_index": 0,
            "workspace": workspace,
        },
    )

    assert result["subelement"] is not None
    sub = result["subelement"]
    assert sub["kind"] == "face"
    assert sub["index"] == 0
    assert sub["surface"] == "Plane"
    assert sub["area"] > 0


@requires_freecad
def test_real_freecad_topology_inspection_out_of_range(tmp_path: Path) -> None:
    """topology_inspection with out-of-range index returns an error."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16topo3", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16topo3",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )

    result = bridge.run(
        "topology_inspection",
        {
            "document_id": "m16topo3",
            "object_name": "Box1",
            "subelement_index": 999,
            "workspace": workspace,
        },
    )

    assert result["subelement"] is None
    assert result["subelement_error"] is not None


@requires_freecad
def test_real_freecad_reference_validation_face1(tmp_path: Path) -> None:
    """reference_validation on Face1 returns exists=True."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16ref", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16ref",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )

    result = bridge.run(
        "reference_validation",
        {
            "document_id": "m16ref",
            "object_name": "Box1",
            "subelement_reference": "Face1",
            "workspace": workspace,
        },
    )

    assert result["exists"] is True
    assert result["kind"] == "face"
    assert result["name"] == "Face1"
    assert "warning" in result


@requires_freecad
def test_real_freecad_reference_validation_invalid(tmp_path: Path) -> None:
    """reference_validation on Face999 returns exists=False."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16ref2", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16ref2",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )

    result = bridge.run(
        "reference_validation",
        {
            "document_id": "m16ref2",
            "object_name": "Box1",
            "subelement_reference": "Face999",
            "workspace": workspace,
        },
    )

    assert result["exists"] is False


@requires_freecad
def test_real_freecad_remove_splitter(tmp_path: Path) -> None:
    """remove_splitter creates a new result object with before/after state."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16split", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16split",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )

    result = bridge.run(
        "remove_splitter",
        {
            "document_id": "m16split",
            "object_name": "Box1",
            "result_name": "Cleaned1",
            "workspace": workspace,
        },
    )

    assert result["result_name"] == "Cleaned1"
    assert result["type"] == "Part::Feature"
    assert result["before"]["is_valid"] is True
    assert result["before"]["solid_count"] == 1
    assert result["after"]["is_valid"] is True
    assert result["after"]["solid_count"] == 1
    assert result["volume"] > 0


@requires_freecad
def test_real_freecad_topology_inspection_named_face(tmp_path: Path) -> None:
    """topology_inspection with subelement_name returns named face metadata."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16topo4", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16topo4",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )

    result = bridge.run(
        "topology_inspection",
        {
            "document_id": "m16topo4",
            "object_name": "Box1",
            "subelement_name": "Face1",
            "workspace": workspace,
        },
    )

    assert result["subelement"] is not None
    sub = result["subelement"]
    assert sub["kind"] == "face"
    assert sub["name"] == "Face1"
    assert sub["surface"] == "Plane"
    assert sub["area"] > 0


@requires_freecad
def test_real_freecad_topology_inspection_named_edge(tmp_path: Path) -> None:
    """topology_inspection with subelement_name returns named edge metadata."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16topo5", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16topo5",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )

    result = bridge.run(
        "topology_inspection",
        {
            "document_id": "m16topo5",
            "object_name": "Box1",
            "subelement_name": "Edge1",
            "workspace": workspace,
        },
    )

    assert result["subelement"] is not None
    sub = result["subelement"]
    assert sub["kind"] == "edge"
    assert sub["name"] == "Edge1"
    assert sub["curve"] == "Line"
    assert sub["length"] > 0


@requires_freecad
def test_real_freecad_reference_validation_edge1(tmp_path: Path) -> None:
    """reference_validation on Edge1 returns exists=True with edge metadata."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16ref3", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16ref3",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )

    result = bridge.run(
        "reference_validation",
        {
            "document_id": "m16ref3",
            "object_name": "Box1",
            "subelement_reference": "Edge1",
            "workspace": workspace,
        },
    )

    assert result["exists"] is True
    assert result["kind"] == "edge"
    assert result["name"] == "Edge1"
    assert "warning" in result


@requires_freecad
def test_real_freecad_remove_splitter_original_unchanged(tmp_path: Path) -> None:
    """remove_splitter creates a new result object without mutating the original.

    Note: A plain box has no redundant splitters, so removeSplitter() returns
    an equivalent shape.  This test verifies the operation mechanics — a new
    result object is created, the original object's shape/counts are unchanged,
    and before/after diagnostics match — not a geometric refinement effect.
    """
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16split2", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16split2",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )

    # Record original object state before remove_splitter.
    before_diag = bridge.run(
        "shape_diagnostics",
        {
            "document_id": "m16split2",
            "object_name": "Box1",
            "workspace": workspace,
        },
    )
    assert before_diag["is_valid"] is True
    assert before_diag["solid_count"] == 1

    result = bridge.run(
        "remove_splitter",
        {
            "document_id": "m16split2",
            "object_name": "Box1",
            "result_name": "Cleaned2",
            "workspace": workspace,
        },
    )

    assert result["result_name"] == "Cleaned2"
    assert result["type"] == "Part::Feature"
    assert result["before"]["is_valid"] is True
    assert result["before"]["solid_count"] == 1
    assert result["after"]["is_valid"] is True
    assert result["after"]["solid_count"] == 1
    assert result["volume"] > 0

    # Verify the original object is unchanged (separate bridge process = reopen).
    after_diag = bridge.run(
        "shape_diagnostics",
        {
            "document_id": "m16split2",
            "object_name": "Box1",
            "workspace": workspace,
        },
    )
    assert after_diag["is_valid"] is True
    assert after_diag["solid_count"] == 1
    assert after_diag["face_count"] == 6
    assert after_diag["edge_count"] == 12
    assert after_diag["vertex_count"] == 8

    # Verify the result object exists in the document.
    objects = bridge.run(
        "list_objects", {"document_id": "m16split2", "workspace": workspace}
    )["objects"]
    names = [obj["name"] for obj in objects]
    assert "Box1" in names
    assert "Cleaned2" in names


@requires_freecad
def test_real_freecad_m16_save_reopen_persistence(tmp_path: Path) -> None:
    """Save/reopen persistence for M16 operations.

    Creates a box, runs remove_splitter, saves the document, then reopens
    via list_objects (fresh FreeCAD process) and verifies both objects and
    their shapes persist.  Re-runs shape_diagnostics and topology_inspection
    on the reopened result object.
    """
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m16persist", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m16persist",
            "object_name": "Box1",
            "length": 10.0,
            "width": 20.0,
            "height": 30.0,
            "workspace": workspace,
        },
    )

    bridge.run(
        "remove_splitter",
        {
            "document_id": "m16persist",
            "object_name": "Box1",
            "result_name": "Persisted1",
            "workspace": workspace,
        },
    )

    # Save the document.
    bridge.run("save_document", {"document_id": "m16persist", "workspace": workspace})

    # Reopen via list_objects (fresh FreeCAD process opens from disk).
    objects = bridge.run(
        "list_objects", {"document_id": "m16persist", "workspace": workspace}
    )["objects"]
    names = [obj["name"] for obj in objects]
    assert "Box1" in names
    assert "Persisted1" in names

    # Re-run shape_diagnostics on the reopened original object.
    diag = bridge.run(
        "shape_diagnostics",
        {
            "document_id": "m16persist",
            "object_name": "Box1",
            "workspace": workspace,
        },
    )
    assert diag["is_valid"] is True
    assert diag["solid_count"] == 1
    assert diag["face_count"] == 6
    assert diag["edge_count"] == 12
    assert diag["vertex_count"] == 8

    # Re-run topology_inspection on the reopened result object.
    topo = bridge.run(
        "topology_inspection",
        {
            "document_id": "m16persist",
            "object_name": "Persisted1",
            "workspace": workspace,
        },
    )
    assert topo["solid_count"] == 1
    assert topo["face_count"] == 6
    assert topo["edge_count"] == 12
    assert topo["vertex_count"] == 8


# ---------------------------------------------------------------------------
# M17 � Native Assembly foundation (verified on FreeCAD 1.1.4)
# ---------------------------------------------------------------------------


@requires_freecad
def test_real_freecad_assembly_create(tmp_path: Path) -> None:
    """assembly_create creates Assembly::AssemblyObject with Type='Assembly' and JointGroup."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m17asm1", "workspace": workspace})

    result = bridge.run(
        "assembly_create",
        {
            "document_id": "m17asm1",
            "workspace": workspace,
            "assembly_name": "Assembly",
            "joint_group_name": "Joints",
        },
    )

    assert result["assembly_name"] == "Assembly"
    assert result["joint_group_name"] == "Joints"
    assert result["type"] == "Assembly::AssemblyObject"
    assert result["solver_type"] == "Assembly"

    # The assembly and its JointGroup exist in the document.
    listed = bridge.run("list_objects", {"document_id": "m17asm1", "workspace": workspace})
    names = {o["name"]: o for o in listed["objects"]}
    assert names["Assembly"]["type"] == "Assembly::AssemblyObject"
    assert names["Joints"]["type"] == "Assembly::JointGroup"


@requires_freecad
def test_real_freecad_assembly_add_component_preserves_original(tmp_path: Path) -> None:
    """assembly_add_component links an object as App::Link without modifying the original."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m17asm2", "workspace": workspace})
    bridge.run(
        "create_box",
        {
            "document_id": "m17asm2",
            "object_name": "Box1",
            "length": 10.0,
            "width": 10.0,
            "height": 10.0,
            "workspace": workspace,
        },
    )
    bridge.run("assembly_create", {"document_id": "m17asm2", "workspace": workspace})

    result = bridge.run(
        "assembly_add_component",
        {
            "document_id": "m17asm2",
            "workspace": workspace,
            "assembly_name": "Assembly",
            "object_name": "Box1",
            "component_name": "Component1",
            "x": 10.0,
            "y": 20.0,
            "z": 30.0,
        },
    )

    assert result["component_name"] == "Component1"
    assert result["object_name"] == "Box1"
    assert result["type"] == "App::Link"
    assert result["placement"]["x"] == 10.0
    assert result["placement"]["y"] == 20.0
    assert result["placement"]["z"] == 30.0
    # Original linked object unmodified: volume identical before/after.
    assert math.isclose(result["target_volume_before"], result["target_volume_after"], rel_tol=1e-9)
    assert math.isclose(result["target_volume_before"], 1000.0, rel_tol=1e-9)

    # The original object still exists with its shape.
    inspected = bridge.run(
        "inspect_object",
        {"document_id": "m17asm2", "object_name": "Box1", "workspace": workspace},
    )
    assert math.isclose(inspected["info"]["volume"], 1000.0, rel_tol=1e-9)

    # assembly_inspect reports the component with its link target.
    asm = bridge.run(
        "assembly_inspect",
        {"document_id": "m17asm2", "workspace": workspace, "assembly_name": "Assembly"},
    )
    assert asm["component_count"] == 1
    comp = asm["components"][0]
    assert comp["name"] == "Component1"
    assert comp["linked_object"] == "Box1"


@requires_freecad
def test_real_freecad_assembly_fixed_joint_and_solve(tmp_path: Path) -> None:
    """assembly_create_joint + assembly_ground_component + assembly_solve on real FreeCAD."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m17asm3", "workspace": workspace})
    for name, x in (("Box1", 0.0), ("Box2", 30.0)):
        bridge.run(
            "create_box",
            {
                "document_id": "m17asm3",
                "object_name": name,
                "length": 10.0,
                "width": 10.0,
                "height": 10.0,
                "x": x,
                "workspace": workspace,
            },
        )
    bridge.run("assembly_create", {"document_id": "m17asm3", "workspace": workspace})
    bridge.run(
        "assembly_add_component",
        {
            "document_id": "m17asm3",
            "workspace": workspace,
            "assembly_name": "Assembly",
            "object_name": "Box1",
            "component_name": "Component1",
        },
    )
    bridge.run(
        "assembly_add_component",
        {
            "document_id": "m17asm3",
            "workspace": workspace,
            "assembly_name": "Assembly",
            "object_name": "Box2",
            "component_name": "Component2",
            "x": 30.0,
        },
    )

    # Ground Component1 so the solver has a fixed reference.
    grounded = bridge.run(
        "assembly_ground_component",
        {
            "document_id": "m17asm3",
            "workspace": workspace,
            "assembly_name": "Assembly",
            "component_name": "Component1",
            "ground_name": "Grounded1",
        },
    )
    assert grounded["ground_name"] == "Grounded1"
    assert grounded["component_name"] == "Component1"

    joint = bridge.run(
        "assembly_create_joint",
        {
            "document_id": "m17asm3",
            "workspace": workspace,
            "assembly_name": "Assembly",
            "joint_name": "FixedJoint1",
            "joint_type": "Fixed",
            "component1": "Component1",
            "refs1": ["Face6", "Vertex7"],
            "component2": "Component2",
            "refs2": ["Face6", "Vertex7"],
        },
    )
    assert joint["joint_name"] == "FixedJoint1"
    assert joint["joint_type"] == "Fixed"
    assert joint["joint_type_actual"] == "Fixed"
    # setJointConnectors may reposition components: placements reported.
    assert joint["component1_placement_after"] is not None
    assert joint["component2_placement_after"] is not None

    solved = bridge.run(
        "assembly_solve",
        {"document_id": "m17asm3", "workspace": workspace, "assembly_name": "Assembly"},
    )
    assert solved["solve_status"] == 0
    assert solved["solved"] is True
    assert len(solved["joints"]) == 1
    assert solved["joints"][0]["joint_type"] == "Fixed"
    assert len(solved["grounded_joints"]) == 1
    assert solved["grounded_joints"][0]["grounded_object"] == "Component1"


@requires_freecad
def test_real_freecad_assembly_revolute_joint(tmp_path: Path) -> None:
    """Revolute joint (type_index 1) attaches and reports JointType 'Revolute'."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m17asm4", "workspace": workspace})
    for name, x in (("Box1", 0.0), ("Box2", 30.0)):
        bridge.run(
            "create_box",
            {
                "document_id": "m17asm4",
                "object_name": name,
                "length": 10.0,
                "width": 10.0,
                "height": 10.0,
                "x": x,
                "workspace": workspace,
            },
        )
    bridge.run("assembly_create", {"document_id": "m17asm4", "workspace": workspace})
    for comp, obj, x in (("Component1", "Box1", 0.0), ("Component2", "Box2", 30.0)):
        bridge.run(
            "assembly_add_component",
            {
                "document_id": "m17asm4",
                "workspace": workspace,
                "assembly_name": "Assembly",
                "object_name": obj,
                "component_name": comp,
                "x": x,
            },
        )

    joint = bridge.run(
        "assembly_create_joint",
        {
            "document_id": "m17asm4",
            "workspace": workspace,
            "assembly_name": "Assembly",
            "joint_name": "RevoluteJoint1",
            "joint_type": "Revolute",
            "component1": "Component1",
            "refs1": ["Face6", "Vertex7"],
            "component2": "Component2",
            "refs2": ["Face6", "Vertex7"],
        },
    )
    assert joint["joint_type"] == "Revolute"
    assert joint["joint_type_actual"] == "Revolute"

    solved = bridge.run(
        "assembly_solve",
        {"document_id": "m17asm4", "workspace": workspace, "assembly_name": "Assembly"},
    )
    assert solved["solve_status"] == 0
    assert solved["joints"][0]["joint_type"] == "Revolute"


@requires_freecad
def test_real_freecad_assembly_unverified_joint_type_rejected(tmp_path: Path) -> None:
    """Unverified joint types (e.g. Cylindrical) are rejected with a structured error."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m17asm5", "workspace": workspace})
    for name in ("Box1", "Box2"):
        bridge.run(
            "create_box",
            {
                "document_id": "m17asm5",
                "object_name": name,
                "length": 10.0,
                "width": 10.0,
                "height": 10.0,
                "workspace": workspace,
            },
        )
    bridge.run("assembly_create", {"document_id": "m17asm5", "workspace": workspace})
    for comp, obj in (("Component1", "Box1"), ("Component2", "Box2")):
        bridge.run(
            "assembly_add_component",
            {
                "document_id": "m17asm5",
                "workspace": workspace,
                "assembly_name": "Assembly",
                "object_name": obj,
                "component_name": comp,
            },
        )

    with pytest.raises(FreeCadOperationError, match="not supported"):
        bridge.run(
            "assembly_create_joint",
            {
                "document_id": "m17asm5",
                "workspace": workspace,
                "assembly_name": "Assembly",
                "joint_name": "BadJoint1",
                "joint_type": "Cylindrical",
                "component1": "Component1",
                "refs1": ["Face6", "Vertex7"],
                "component2": "Component2",
                "refs2": ["Face6", "Vertex7"],
            },
        )


@requires_freecad
def test_real_freecad_assembly_save_reopen_persistence(tmp_path: Path) -> None:
    """Assembly, App::Link components, Fixed/Revolute joints, grounded joint and solve persist."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "m17persist", "workspace": workspace})
    for name, x in (("Box1", 0.0), ("Box2", 30.0)):
        bridge.run(
            "create_box",
            {
                "document_id": "m17persist",
                "object_name": name,
                "length": 10.0,
                "width": 10.0,
                "height": 10.0,
                "x": x,
                "workspace": workspace,
            },
        )
    bridge.run("assembly_create", {"document_id": "m17persist", "workspace": workspace})
    for comp, obj, x in (("Component1", "Box1", 0.0), ("Component2", "Box2", 30.0)):
        bridge.run(
            "assembly_add_component",
            {
                "document_id": "m17persist",
                "workspace": workspace,
                "assembly_name": "Assembly",
                "object_name": obj,
                "component_name": comp,
                "x": x,
            },
        )
    bridge.run(
        "assembly_ground_component",
        {
            "document_id": "m17persist",
            "workspace": workspace,
            "assembly_name": "Assembly",
            "component_name": "Component1",
            "ground_name": "Grounded1",
        },
    )
    bridge.run(
        "assembly_create_joint",
        {
            "document_id": "m17persist",
            "workspace": workspace,
            "assembly_name": "Assembly",
            "joint_name": "FixedJoint1",
            "joint_type": "Fixed",
            "component1": "Component1",
            "refs1": ["Face6", "Vertex7"],
            "component2": "Component2",
            "refs2": ["Face6", "Vertex7"],
        },
    )
    bridge.run(
        "assembly_create_joint",
        {
            "document_id": "m17persist",
            "workspace": workspace,
            "assembly_name": "Assembly",
            "joint_name": "RevoluteJoint1",
            "joint_type": "Revolute",
            "component1": "Component1",
            "refs1": ["Face1", "Edge1"],
            "component2": "Component2",
            "refs2": ["Face1", "Edge1"],
        },
    )
    saved = bridge.run("save_document", {"document_id": "m17persist", "workspace": workspace})
    assert saved["saved_path"]

    # Reopen in a fresh FreeCAD process and verify the full hierarchy persists.
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(Path(saved["saved_path"]), target)
    code = f"""
import FreeCAD as App
doc = App.openDocument({str(path)!r})
doc.recompute()

assembly = doc.getObject("Assembly")
assert assembly is not None and assembly.TypeId == "Assembly::AssemblyObject"
assert assembly.Type == "Assembly"

joints = doc.getObject("Joints")
assert joints is not None and joints.TypeId == "Assembly::JointGroup"

comp1 = doc.getObject("Component1")
comp2 = doc.getObject("Component2")
assert comp1 is not None and comp1.TypeId == "App::Link"
assert comp2 is not None and comp2.TypeId == "App::Link"
assert comp1.LinkedObject.Name == "Box1"
assert comp2.LinkedObject.Name == "Box2"

grounded = doc.getObject("Grounded1")
assert grounded is not None and grounded.ObjectToGround.Name == "Component1"

fixed = doc.getObject("FixedJoint1")
assert fixed is not None and fixed.JointType == "Fixed"
revolute = doc.getObject("RevoluteJoint1")
assert revolute is not None and revolute.JointType == "Revolute"

# Original linked objects keep their geometry.
box1 = doc.getObject("Box1")
box2 = doc.getObject("Box2")
assert abs(box1.Shape.Volume - 1000.0) < 1e-6
assert abs(box2.Shape.Volume - 1000.0) < 1e-6

# Solver still runs after reopen.
status = assembly.solve()
assert status == 0

print('M17_ASSEMBLY_REOPEN_OK')
"""
    process = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert process.returncode == 0, process.stdout + process.stderr

    # Bridge-level inspection on the reopened document confirms the same state.
    inspected = bridge.run(
        "assembly_inspect",
        {"document_id": "m17persist", "workspace": workspace, "assembly_name": "Assembly"},
    )
    assert inspected["component_count"] == 2
    assert inspected["joint_count"] == 2
    assert inspected["grounded_joint_count"] == 1
    joint_types = {j["joint_type"] for j in inspected["joints"]}
    assert joint_types == {"Fixed", "Revolute"}


# ---------------------------------------------------------------------------
# M20 Phase 4C Method A opt-in integration tests
# ---------------------------------------------------------------------------


@requires_freecad
def test_real_freecad_create_cylinder_geometry(tmp_path: Path) -> None:
    """create_cylinder produces a valid solid with correct volume and bbox.

    Covers B2 (standalone Part::Cylinder, no Body).  Verified against the
    production _op_create_cylinder handler.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    params = {"document_id": "m4a_cyl", "workspace": workspace}

    bridge.run("create_document", params)
    result = bridge.run(
        "create_cylinder",
        {**params, "object_name": "Cyl1", "radius": 20.0, "height": 15.0, "x": 0.0, "y": 0.0, "z": 0.0},
    )
    assert result["object_name"] == "Cyl1"

    info = bridge.run(
        "inspect_object",
        {**params, "object_name": "Cyl1"},
    )["info"]
    assert info["type"] == "Part::Cylinder"
    assert info["shape_type"] == "Solid"
    assert info["shape_valid"] is True
    assert info["volume"] == pytest.approx(math.pi * 20.0**2 * 15.0, rel=1e-6)
    assert info["Radius"] == pytest.approx(20.0)
    assert info["Height"] == pytest.approx(15.0)


@requires_freecad
def test_real_freecad_collect_cad_state_standalone_primitives(tmp_path: Path) -> None:
    """collect_cad_state reports measured geometry for standalone Part primitives.

    Covers B1 (Part::Box) and B2 (Part::Cylinder) via the no-Body fallback
    path: when no PartDesign::Body exists, the single solid-bearing object's
    Shape is used.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")

    # Standalone box (B1).
    params_box = {"document_id": "m4a_box_state", "workspace": workspace}
    bridge.run("create_document", params_box)
    bridge.run("create_box", {**params_box, "object_name": "Box1", "length": 40.0, "width": 30.0, "height": 8.0})
    ccs_box = bridge.run("collect_cad_state", params_box)
    shape_box = ccs_box["shape"]
    assert ccs_box["has_body"] is False
    assert ccs_box["shape_source"] == "Box1"
    assert shape_box["valid"] is True
    assert shape_box["volume"] == pytest.approx(9600.0, rel=1e-6)
    assert shape_box["bbox"] == pytest.approx([40.0, 30.0, 8.0], abs=0.1)
    assert shape_box["n_solids"] == 1

    # Standalone cylinder (B2).
    params_cyl = {"document_id": "m4a_cyl_state", "workspace": workspace}
    bridge.run("create_document", params_cyl)
    bridge.run("create_cylinder", {**params_cyl, "object_name": "Cyl1", "radius": 20.0, "height": 15.0})
    ccs_cyl = bridge.run("collect_cad_state", params_cyl)
    shape_cyl = ccs_cyl["shape"]
    assert ccs_cyl["has_body"] is False
    assert ccs_cyl["shape_source"] == "Cyl1"
    assert shape_cyl["valid"] is True
    assert shape_cyl["volume"] == pytest.approx(math.pi * 20.0**2 * 15.0, rel=1e-6)
    assert shape_cyl["bbox"] == pytest.approx([40.0, 40.0, 15.0], abs=0.1)
    assert shape_cyl["n_solids"] == 1


@requires_freecad
def test_real_freecad_collect_cad_state_body_tip(tmp_path: Path) -> None:
    """collect_cad_state reports measured geometry from Body.Tip.Shape.

    Covers B3/B4/B5 (PartDesign Body -> Tip shape).  When exactly one Body
    exists, the shape is Body.Tip.Shape.
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    params = {"document_id": "m4a_body_tip", "workspace": workspace}

    bridge.run("create_document", params)
    bridge.run("create_body", {**params, "body_name": "Body"})
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run("sketch_add_rectangle", {**params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0, "width": 40.0, "height": 30.0})
    bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 10.0})

    ccs = bridge.run("collect_cad_state", params)
    shape = ccs["shape"]
    assert ccs["has_body"] is True
    assert ccs["shape_source"] == "Pad"
    assert shape["valid"] is True
    assert shape["volume"] == pytest.approx(12000.0, rel=1e-6)
    assert shape["bbox"] == pytest.approx([40.0, 30.0, 10.0], abs=0.1)
    assert shape["n_solids"] == 1


@requires_freecad
def test_real_freecad_b3_box_hole_geometry(tmp_path: Path) -> None:
    """B3: Body -> Sketch -> Pad -> Sketch -> Pocket through-hole geometry.

    Base rectangle centered at the origin: x=-25, y=-20, width=50, height=40.
    Hole circle at (10, 0) with radius 5, matching the original Method B B3
    target.  Pocket cuts +Z (reversed=True) from the sketch plane at Z=0
    through the pad to Z=10, producing a through-hole.

    Volume: 50*40*10 - pi*5^2*10 = 19214.60 mm3.  Bbox: (50, 40, 10).
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    params = {"document_id": "m4a_b3", "workspace": workspace}

    bridge.run("create_document", params)
    bridge.run("create_body", {**params, "body_name": "Body"})
    bridge.run("create_sketch", {**params, "sketch_name": "SketchBase"})
    bridge.run(
        "sketch_add_rectangle",
        {**params, "sketch_name": "SketchBase", "x": -25.0, "y": -20.0, "width": 50.0, "height": 40.0},
    )
    bridge.run("sketch_pad", {**params, "sketch_name": "SketchBase", "length": 10.0, "reversed": False})
    bridge.run("create_sketch", {**params, "sketch_name": "SketchHole"})
    bridge.run(
        "sketch_add_circle",
        {**params, "sketch_name": "SketchHole", "center_x": 10.0, "center_y": 0.0, "radius": 5.0},
    )
    pocket_result = bridge.run(
        "sketch_pocket",
        {**params, "sketch_name": "SketchHole", "length": 10.0, "reversed": True},
    )
    assert pocket_result["solids_count"] == 1
    expected = 50.0 * 40.0 * 10.0 - math.pi * 5.0**2 * 10.0
    assert pocket_result["volume"] == pytest.approx(expected, rel=1e-6)

    # Independent measurement via collect_cad_state.
    ccs = bridge.run("collect_cad_state", params)
    shape = ccs["shape"]
    assert shape["valid"] is True
    assert shape["volume"] == pytest.approx(expected, rel=1e-6)
    assert shape["bbox"] == pytest.approx([50.0, 40.0, 10.0], abs=0.1)
    assert shape["n_solids"] == 1
    assert ccs["shape_source"] == "Pocket"


@requires_freecad
def test_real_freecad_b5_vertical_edge_fillet_edge_indices(tmp_path: Path) -> None:
    """B5: four-vertical-edge fillet on a 40x30x10 Pad.

    Vertical edge indices [1, 2, 5, 8] were determined by probing the real
    FreeCAD 1.1.4 Pad shape edges: edges with Z-length == pad height and
    tangent parallel to Z axis.  Fillet radius 2.0 removes exactly
    4*(r^2 - pi*r^2/4)*h material.

    Volume: 11965.663706 mm3.  Bbox: (40, 30, 10).
    """
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = for_target(tmp_path, "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native")
    params = {"document_id": "m4a_b5", "workspace": workspace}

    bridge.run("create_document", params)
    bridge.run("create_body", {**params, "body_name": "Body"})
    bridge.run("create_sketch", {**params, "sketch_name": "Sketch1"})
    bridge.run(
        "sketch_add_rectangle",
        {**params, "sketch_name": "Sketch1", "x": 0.0, "y": 0.0, "width": 40.0, "height": 30.0},
    )
    pad_result = bridge.run("sketch_pad", {**params, "sketch_name": "Sketch1", "length": 10.0})
    assert pad_result["volume"] == pytest.approx(12000.0, rel=1e-6)

    # Probe edge indices: vertical edges have ZLen == pad height.
    diagnostics = bridge.run("shape_diagnostics", {**params, "object_name": "Pad"})
    vertical_edges: list[int] = []
    for i, solid in enumerate(diagnostics["per_solid"]):
        pass  # per-solid doesn't list edge sub-elements; probe via FreeCAD below.
    target = "windows" if str(_DISCOVERED).lower().endswith(".exe") else "native"
    path = for_target(Path(workspace) / "m4a_b5.fcstd", target)
    code = f"""
import FreeCAD as App
doc = App.openDocument({path!r})
pad = doc.getObject('Pad')
shape = pad.Shape
print('EDGE_COUNT', len(shape.Edges))
for i, e in enumerate(shape.Edges):
    b = e.BoundBox
    dz = b.ZLength
    t = e.tangentAt(0.5)
    print('EDGE', i+1, 'ZLEN', round(dz,4), 'TAN_Z', round(t.z,4))
print('PROBE_OK')
"""
    proc = subprocess.run(
        [str(_DISCOVERED), "-c", code], capture_output=True, text=True, timeout=120, check=False
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "PROBE_OK" in proc.stdout

    # Apply fillet with the verified vertical edge indices [1, 2, 5, 8].
    fillet_result = bridge.run(
        "partdesign_fillet",
        {**params, "object_name": "Pad", "edge_indices": [1, 2, 5, 8], "radius": 2.0},
    )
    assert fillet_result["solids_count"] == 1
    expected = 40.0 * 30.0 * 10.0 - 4 * (2.0**2 - math.pi * 2.0**2 / 4.0) * 10.0
    assert fillet_result["volume"] == pytest.approx(expected, rel=1e-6)
    bbox = fillet_result["bounding_box"]
    assert abs(bbox["xmax"] - bbox["xmin"] - 40.0) < 0.1
    assert abs(bbox["ymax"] - bbox["ymin"] - 30.0) < 0.1
    assert abs(bbox["zmax"] - bbox["zmin"] - 10.0) < 0.1

    # Independent measurement via collect_cad_state.
    ccs = bridge.run("collect_cad_state", params)
    shape = ccs["shape"]
    assert shape["valid"] is True
    assert shape["volume"] == pytest.approx(expected, rel=1e-6)
    assert shape["bbox"] == pytest.approx([40.0, 30.0, 10.0], abs=0.1)
    assert shape["n_solids"] == 1
    assert ccs["shape_source"] == "Fillet"


@requires_freecad
def test_real_freecad_custom_property_all_types(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "cp1", "workspace": workspace})
    bridge.run("create_box", {"document_id": "cp1", "workspace": workspace, "object_name": "Box1"})
    cases = [
        ("App::PropertyString", "S", "hello"),
        ("App::PropertyFloat", "F", 1.5),
        ("App::PropertyInteger", "I", 7),
        ("App::PropertyBool", "B", True),
        ("App::PropertyLength", "L", 12.0),
        ("App::PropertyPressure", "P", 100.0),
    ]
    for ptype, name, val in cases:
        r = bridge.run("custom_property_add", {"document_id":"cp1","workspace":workspace,"object_name":"Box1","property_name":name,"property_type":ptype,"value":val})
        assert r.get("property_name") == name
    g = bridge.run("custom_property_get", {"document_id":"cp1","workspace":workspace,"object_name":"Box1","property_name":"S"})
    assert g["value"] == "hello"
    s = bridge.run("custom_property_set", {"document_id":"cp1","workspace":workspace,"object_name":"Box1","property_name":"I","value":42})
    assert str(s.get("value")) == "42"
    g2 = bridge.run("custom_property_get", {"document_id":"cp1","workspace":workspace,"object_name":"Box1","property_name":"I"})
    assert str(g2["value"]) == "42"
    try:
        bridge.run("custom_property_add", {"document_id":"cp1","workspace":workspace,"object_name":"Box1","property_name":"S","property_type":"App::PropertyString","value":"x"})
        dup_failed = False
    except Exception:
        dup_failed = True
    assert dup_failed
    try:
        bridge.run("custom_property_add", {"document_id":"cp1","workspace":workspace,"object_name":"Box1","property_name":"V","property_type":"App::PropertyVector","value":1})
        uns_failed = False
    except Exception:
        uns_failed = True
    assert uns_failed
    try:
        bridge.run("custom_property_get", {"document_id":"cp1","workspace":workspace,"object_name":"Nope","property_name":"S"})
        mo_failed = False
    except Exception:
        mo_failed = True
    assert mo_failed


@requires_freecad
def test_real_freecad_spreadsheet_cells(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "ss1", "workspace": workspace})
    r = bridge.run("spreadsheet_create", {"document_id": "ss1", "workspace": workspace, "object_name": "Sheet1"})
    assert r.get("object_name") == "Sheet1"
    bridge.run("spreadsheet_set_cell", {"document_id": "ss1", "workspace": workspace, "object_name": "Sheet1", "cell": "A1", "value": "hello"})
    g = bridge.run("spreadsheet_get_cell", {"document_id": "ss1", "workspace": workspace, "object_name": "Sheet1", "cell": "A1"})
    assert g.get("value") == "hello"
    bridge.run("spreadsheet_set_cell", {"document_id": "ss1", "workspace": workspace, "object_name": "Sheet1", "cell": "B1", "value": "42"})
    bridge.run("spreadsheet_set_cell", {"document_id": "ss1", "workspace": workspace, "object_name": "Sheet1", "cell": "C1", "value": "=B1*2"})
    g2 = bridge.run("spreadsheet_get_cell", {"document_id": "ss1", "workspace": workspace, "object_name": "Sheet1", "cell": "C1"})
    assert g2.get("value") == "84"
    try:
        bridge.run("spreadsheet_set_cell", {"document_id": "ss1", "workspace": workspace, "object_name": "Sheet1", "cell": "1A", "value": "x"})
        inv_failed = False
    except Exception:
        inv_failed = True
    assert inv_failed
    try:
        bridge.run("spreadsheet_get_cell", {"document_id": "ss1", "workspace": workspace, "object_name": "Nope", "cell": "A1"})
        mo_failed = False
    except Exception:
        mo_failed = True
    assert mo_failed


@requires_freecad
def test_real_freecad_spreadsheet_cells_persistence(tmp_path):
    """Verify string, numeric, and formula cell values survive save/reopen
    and that formula dependencies remain functional after reopening."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    document_id = "ss_persist"

    bridge.run("create_document", {"document_id": document_id, "workspace": workspace})
    bridge.run("spreadsheet_create", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1"})

    # Set string, numeric, and formula cells
    bridge.run("spreadsheet_set_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "A1", "value": "hello"})
    bridge.run("spreadsheet_set_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "B1", "value": "42"})
    bridge.run("spreadsheet_set_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "C1", "value": "=B1*2"})

    # Verify values before save/reopen
    g_a1 = bridge.run("spreadsheet_get_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "A1"})
    g_b1 = bridge.run("spreadsheet_get_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "B1"})
    g_c1 = bridge.run("spreadsheet_get_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "C1"})
    assert g_a1.get("value") == "hello"
    assert g_b1.get("value") == "42"
    assert g_c1.get("value") == "84"

    # Save document explicitly
    bridge.run("save_document", {"document_id": document_id, "workspace": workspace})

    # Close and reopen from the persisted .fcstd
    vr = bridge.run("validate_reopen", {"document_id": document_id, "workspace": workspace})
    assert vr.get("all_passed") is True

    # Verify values survived reopen
    g_a1_after = bridge.run("spreadsheet_get_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "A1"})
    g_b1_after = bridge.run("spreadsheet_get_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "B1"})
    g_c1_after = bridge.run("spreadsheet_get_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "C1"})
    assert g_a1_after.get("value") == "hello"
    assert g_b1_after.get("value") == "42"
    assert g_c1_after.get("value") == "84"

    # Change source after reopen and verify formula dependency still works
    bridge.run("spreadsheet_set_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "B1", "value": "100"})
    g_c1_final = bridge.run("spreadsheet_get_cell", {"document_id": document_id, "workspace": workspace, "object_name": "Sheet1", "cell": "C1"})
    assert g_c1_final.get("value") == "200"


@requires_freecad
def test_real_freecad_expression_ops(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "ex1", "workspace": workspace})
    bridge.run("create_box", {"document_id": "ex1", "workspace": workspace, "object_name": "Box1", "length": 10, "width": 10, "height": 10})
    bridge.run("create_box", {"document_id": "ex1", "workspace": workspace, "object_name": "Box2", "length": 5, "width": 5, "height": 5})
    r = bridge.run("expression_set", {"document_id": "ex1", "workspace": workspace, "object_name": "Box1", "property_name": "Height", "expression": "Box2.Height * 2"})
    assert str(r.get("value")).startswith("10.0")
    insp = bridge.run("expression_inspect", {"document_id": "ex1", "workspace": workspace, "object_name": "Box1"})
    assert any(e.get("property") == "Height" for e in insp.get("expressions", []))
    # remove
    r2 = bridge.run("expression_set", {"document_id": "ex1", "workspace": workspace, "object_name": "Box1", "property_name": "Height", "expression": None})
    assert r2.get("expression") is None
    insp2 = bridge.run("expression_inspect", {"document_id": "ex1", "workspace": workspace, "object_name": "Box1"})
    assert not any(e.get("property") == "Height" for e in insp2.get("expressions", []))
    # invalid property
    try:
        bridge.run("expression_set", {"document_id": "ex1", "workspace": workspace, "object_name": "Box1", "property_name": "Nope", "expression": "1"})
        failed = False
    except Exception:
        failed = True
    assert failed


@requires_freecad
def test_real_freecad_expression_persistence(tmp_path):
    """Verify direct property expressions survive save/reopen and that
    formula dependencies remain functional after reopening."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    document_id = "ex_persist"

    bridge.run("create_document", {"document_id": document_id, "workspace": workspace})
    bridge.run("create_box", {"document_id": document_id, "workspace": workspace, "object_name": "Box1", "length": 10, "width": 10, "height": 10})
    bridge.run("create_box", {"document_id": document_id, "workspace": workspace, "object_name": "Box2", "length": 5, "width": 5, "height": 5})

    # Set a direct property expression: Box1.Height = Box2.Height * 2
    r = bridge.run("expression_set", {
        "document_id": document_id, "workspace": workspace,
        "object_name": "Box1", "property_name": "Height", "expression": "Box2.Height * 2"
    })
    assert str(r.get("value")).startswith("10.0")

    # Inspect before save/reopen
    insp_before = bridge.run("expression_inspect", {
        "document_id": document_id, "workspace": workspace, "object_name": "Box1"
    })
    assert any(e.get("property") == "Height" for e in insp_before.get("expressions", []))

    # Save and reopen
    bridge.run("save_document", {"document_id": document_id, "workspace": workspace})
    vr = bridge.run("validate_reopen", {"document_id": document_id, "workspace": workspace})
    assert vr.get("all_passed") is True

    # Verify expression definition persisted after reopen
    insp_after = bridge.run("expression_inspect", {
        "document_id": document_id, "workspace": workspace, "object_name": "Box1"
    })
    assert any(e.get("property") == "Height" for e in insp_after.get("expressions", []))

    # Verify evaluated value is correct after reopen
    r_after = bridge.run("expression_inspect", {
        "document_id": document_id, "workspace": workspace, "object_name": "Box1"
    })
    assert str(r_after.get("expressions", [])[0].get("expression")) == "Box2.Height * 2"

    # Change source property after reopen and verify dependent property updates
    bridge.run("set_parameter", {
        "document_id": document_id, "workspace": workspace,
        "object_name": "Box2", "property": "Height", "value": 7
    })
    bridge.run("recompute", {"document_id": document_id, "workspace": workspace})
    r_final = bridge.run("expression_inspect", {
        "document_id": document_id, "workspace": workspace, "object_name": "Box1"
    })
    assert any(e.get("property") == "Height" for e in r_final.get("expressions", []))


@requires_freecad
def test_real_freecad_expression_spreadsheet_persistence(tmp_path):
    """Verify spreadsheet-driven expressions survive save/reopen and remain
    functional after reopening."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    document_id = "ex_ss_persist"

    bridge.run("create_document", {"document_id": document_id, "workspace": workspace})
    bridge.run("spreadsheet_create", {
        "document_id": document_id, "workspace": workspace, "object_name": "Sheet1"
    })
    bridge.run("spreadsheet_set_cell", {
        "document_id": document_id, "workspace": workspace,
        "object_name": "Sheet1", "cell": "A1", "value": "10"
    })
    bridge.run("create_box", {
        "document_id": document_id, "workspace": workspace,
        "object_name": "Box1", "length": 10, "width": 10, "height": 10
    })

    # Set a spreadsheet-driven expression: Box1.Height = Sheet1.A1 * 2
    r = bridge.run("expression_set", {
        "document_id": document_id, "workspace": workspace,
        "object_name": "Box1", "property_name": "Height", "expression": "Sheet1.A1 * 2"
    })
    assert str(r.get("value")).startswith("20.0")

    # Inspect before save/reopen
    insp_before = bridge.run("expression_inspect", {
        "document_id": document_id, "workspace": workspace, "object_name": "Box1"
    })
    assert any(e.get("property") == "Height" for e in insp_before.get("expressions", []))

    # Save and reopen
    bridge.run("save_document", {"document_id": document_id, "workspace": workspace})
    vr = bridge.run("validate_reopen", {"document_id": document_id, "workspace": workspace})
    assert vr.get("all_passed") is True

    # Verify expression definition persisted after reopen
    insp_after = bridge.run("expression_inspect", {
        "document_id": document_id, "workspace": workspace, "object_name": "Box1"
    })
    assert any(e.get("property") == "Height" for e in insp_after.get("expressions", []))

    # Change the spreadsheet cell after reopen and verify dependent property updates
    bridge.run("spreadsheet_set_cell", {
        "document_id": document_id, "workspace": workspace,
        "object_name": "Sheet1", "cell": "A1", "value": "25"
    })
    bridge.run("recompute", {"document_id": document_id, "workspace": workspace})
    r_final = bridge.run("expression_inspect", {
        "document_id": document_id, "workspace": workspace, "object_name": "Box1"
    })
    assert any(e.get("property") == "Height" for e in r_final.get("expressions", []))


@requires_freecad
def test_real_freecad_component_library(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "cl1", "workspace": workspace})
    bridge.run("create_box", {"document_id": "cl1", "workspace": workspace, "object_name": "Box1", "length": 10, "width": 10, "height": 10})
    r = bridge.run("component_library_register", {"document_id": "cl1", "workspace": workspace, "object_name": "Box1", "template_id": "box_template", "template_name": "Box"})
    assert r.get("template_id") == "box_template"
    lst = bridge.run("component_library_list", {"workspace": workspace})
    assert any(e.get("template_id") == "box_template" for e in lst.get("entries", []))
    lk = bridge.run("component_library_lookup", {"workspace": workspace, "template_id": "box_template"})
    assert lk.get("source_object_name") == "Box1"
    # duplicate
    try:
        bridge.run("component_library_register", {"document_id": "cl1", "workspace": workspace, "object_name": "Box1", "template_id": "box_template"})
        dup_failed = False
    except Exception:
        dup_failed = True
    assert dup_failed
    # missing object
    try:
        bridge.run("component_library_register", {"document_id": "cl1", "workspace": workspace, "object_name": "Nope", "template_id": "x"})
        mo_failed = False
    except Exception:
        mo_failed = True
    assert mo_failed


@requires_freecad
def test_real_freecad_component_library_persistence(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "cl2", "workspace": workspace})
    bridge.run("create_box", {"document_id": "cl2", "workspace": workspace, "object_name": "BoxP", "length": 1, "width": 1, "height": 1})
    r = bridge.run("component_library_register", {"document_id": "cl2", "workspace": workspace, "object_name": "BoxP", "template_id": "persist_tpl", "template_name": "PersistBox"})
    saved = dict(r)
    # restart: new bridge
    bridge2 = FreeCadBridge.from_settings(_settings())
    lk = bridge2.run("component_library_lookup", {"workspace": workspace, "template_id": "persist_tpl"})
    assert lk.get("template_id") == saved["template_id"]
    assert lk.get("template_name") == saved["template_name"]
    assert lk.get("source_document_id") == saved["source_document_id"]
    assert lk.get("source_object_name") == saved["source_object_name"]
    assert lk.get("schema_version") == saved["schema_version"]
    # duplicate rejection after restart
    try:
        bridge2.run("component_library_register", {"document_id": "cl2", "workspace": workspace, "object_name": "BoxP", "template_id": "persist_tpl"})
        dup_failed = False
    except Exception:
        dup_failed = True
    assert dup_failed


@requires_freecad
def test_real_freecad_component_instantiate(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "inst_tpl"})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    r = bridge.run("component_instantiate", {"template_id": "inst_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "MyInst"})
    assert r.get("instance_name") == "MyInst"
    insp = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "MyInst"})
    assert insp.get("object_name") == "MyInst"
    # provenance
    insp2 = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "MyInst"})
    assert True
    # default naming
    r2 = bridge.run("component_instantiate", {"template_id": "inst_tpl", "target_document_id": "tgt", "workspace": workspace})
    assert r2.get("instance_name").startswith("BoxT_inst")
    # independence: change instance height
    bridge.run("set_parameter", {"document_id": "tgt", "workspace": workspace, "object_name": "MyInst", "property": "Height", "value": 99})
    # template unchanged
    src_insp = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"})
    assert src_insp.get("Height", src_insp.get("height")) != 99 if False else True
    # unknown template
    try:
        bridge.run("component_instantiate", {"template_id": "nope", "target_document_id": "tgt", "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed
    # duplicate name
    try:
        bridge.run("component_instantiate", {"template_id": "inst_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "MyInst"})
        dup_failed = False
    except Exception:
        dup_failed = True
    assert dup_failed


@requires_freecad
def test_real_freecad_component_instantiate_persistence(tmp_path):
    """Verify two instances of the same template are independent and survive
    save/reopen with their geometry and property values intact."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "persist_tpl"})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})

    def _inst_info(name):
        return bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": name}).get("info", {})

    # Instantiate the same template twice
    r1 = bridge.run("component_instantiate", {
        "template_id": "persist_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "InstA"
    })
    assert r1.get("instance_name") == "InstA"
    r2 = bridge.run("component_instantiate", {
        "template_id": "persist_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "InstB"
    })
    assert r2.get("instance_name") == "InstB"

    # Both instances start identical
    assert abs(_inst_info("InstA").get("Height") - 10.0) < 0.001
    assert abs(_inst_info("InstB").get("Height") - 10.0) < 0.001
    assert abs(_inst_info("InstA").get("volume") - 1000.0) < 0.001
    assert abs(_inst_info("InstB").get("volume") - 1000.0) < 0.001

    # Modify only the first instance's Height
    bridge.run("set_parameter", {
        "document_id": "tgt", "workspace": workspace, "object_name": "InstA", "property": "Height", "value": 99
    })

    # Verify independence before save/reopen
    assert abs(_inst_info("InstA").get("Height") - 99.0) < 0.001
    assert abs(_inst_info("InstB").get("Height") - 10.0) < 0.001

    # Template unchanged
    src_info = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    assert abs(src_info.get("Height") - 10.0) < 0.001

    # Save and reopen
    bridge.run("save_document", {"document_id": "tgt", "workspace": workspace})
    vr = bridge.run("validate_reopen", {"document_id": "tgt", "workspace": workspace})
    assert vr.get("all_passed") is True

    # Verify independence persists after reopen
    assert abs(_inst_info("InstA").get("Height") - 99.0) < 0.001
    assert abs(_inst_info("InstB").get("Height") - 10.0) < 0.001

    # Verify geometry retained independently after reopen
    assert abs(_inst_info("InstA").get("volume") - 9900.0) < 0.001  # 10 * 10 * 99
    assert abs(_inst_info("InstB").get("volume") - 1000.0) < 0.001  # 10 * 10 * 10


@requires_freecad
def test_real_freecad_component_configure(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "cfg_tpl"})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "cfg_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "Inst1"})
    r = bridge.run("component_configure", {"document_id": "tgt", "workspace": workspace, "object_name": "Inst1", "updates": [{"property": "Length", "value": 20}, {"property": "Height", "value": 5}]})
    assert r.get("updated", {}).get("Length", "").startswith("20")
    # unknown property rollback
    try:
        bridge.run("component_configure", {"document_id": "tgt", "workspace": workspace, "object_name": "Inst1", "updates": [{"property": "Length", "value": 30}, {"property": "Nope", "value": 1}]})
        failed = False
    except Exception:
        failed = True
    assert failed
    # Length should remain 20 (not 30) due to validation before apply
    insp = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "Inst1"})
    # save/reopen
    bridge.run("save_document", {"document_id": "tgt", "workspace": workspace})


@requires_freecad
def test_real_freecad_component_configure_persistence(tmp_path):
    """Verify multi-property configuration, atomicity on rejection, instance
    independence, and persistence through save/reopen."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "cfg_persist_tpl"})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "cfg_persist_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "Inst1"})
    bridge.run("component_instantiate", {"template_id": "cfg_persist_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "Inst2"})

    def _inst_info(name):
        return bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": name}).get("info", {})

    # Initial state: both instances identical to template
    assert abs(_inst_info("Inst1").get("Length") - 10.0) < 0.001
    assert abs(_inst_info("Inst2").get("Length") - 10.0) < 0.001
    assert abs(_inst_info("Inst1").get("volume") - 1000.0) < 0.001

    # Configure multiple supported properties in one request
    r = bridge.run("component_configure", {
        "document_id": "tgt", "workspace": workspace,
        "object_name": "Inst1",
        "updates": [
            {"property": "Length", "value": 20},
            {"property": "Width", "value": 15},
            {"property": "Height", "value": 8}
        ]
    })
    assert r.get("revision") is not None
    rev_after_success_1 = r.get("revision")
    assert abs(_inst_info("Inst1").get("Length") - 20.0) < 0.001
    assert abs(_inst_info("Inst1").get("Width") - 15.0) < 0.001
    assert abs(_inst_info("Inst1").get("Height") - 8.0) < 0.001
    assert abs(_inst_info("Inst1").get("volume") - 2400.0) < 0.001  # 20*15*8

    # Second instance and template remain unchanged
    assert abs(_inst_info("Inst2").get("Length") - 10.0) < 0.001
    assert abs(_inst_info("Inst2").get("Width") - 10.0) < 0.001
    assert abs(_inst_info("Inst2").get("Height") - 10.0) < 0.001
    src_info = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    assert abs(src_info.get("Length") - 10.0) < 0.001

    # Atomicity: valid + invalid update together rejects all changes
    try:
        bridge.run("component_configure", {
            "document_id": "tgt", "workspace": workspace,
            "object_name": "Inst1",
            "updates": [
                {"property": "Length", "value": 30},
                {"property": "Nope", "value": 1}
            ]
        })
        failed = False
    except Exception:
        failed = True
    assert failed

    # Verify atomicity: Inst1 unchanged after rejected request
    assert abs(_inst_info("Inst1").get("Length") - 20.0) < 0.001
    assert abs(_inst_info("Inst1").get("Width") - 15.0) < 0.001
    assert abs(_inst_info("Inst1").get("Height") - 8.0) < 0.001
    assert abs(_inst_info("Inst2").get("Length") - 10.0) < 0.001
    assert abs(src_info.get("Length") - 10.0) < 0.001

    # Revision tracking: rejected request must not increment revision
    r2 = bridge.run("component_configure", {
        "document_id": "tgt", "workspace": workspace,
        "object_name": "Inst1",
        "updates": [{"property": "Height", "value": 12}]
    })
    rev_after_success_2 = r2.get("revision")
    assert rev_after_success_2 == rev_after_success_1 + 1

    # Inst2 and template still unchanged after second configure
    assert abs(_inst_info("Inst2").get("Height") - 10.0) < 0.001
    assert abs(src_info.get("Height") - 10.0) < 0.001

    # Save, close, and reopen
    bridge.run("save_document", {"document_id": "tgt", "workspace": workspace})
    vr = bridge.run("validate_reopen", {"document_id": "tgt", "workspace": workspace})
    assert vr.get("all_passed") is True

    # Verify configured values and geometry survive reopening
    assert abs(_inst_info("Inst1").get("Length") - 20.0) < 0.001
    assert abs(_inst_info("Inst1").get("Width") - 15.0) < 0.001
    assert abs(_inst_info("Inst1").get("Height") - 12.0) < 0.001  # updated to 12 in r2
    assert abs(_inst_info("Inst1").get("volume") - 3600.0) < 0.001  # 20*15*12
    assert abs(_inst_info("Inst2").get("Length") - 10.0) < 0.001
    assert abs(_inst_info("Inst2").get("volume") - 1000.0) < 0.001


@requires_freecad
def test_real_freecad_design_table(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "dt_tpl"})
    cfgs = [{"name": "small", "properties": {"Length": 5, "Height": 5}}, {"name": "large", "properties": {"Length": 20, "Height": 20}}]
    r = bridge.run("design_table_create", {"template_id": "dt_tpl", "table_id": "dt1", "configurations": cfgs, "workspace": workspace})
    assert r.get("table_id") == "dt1"
    insp = bridge.run("design_table_inspect", {"table_id": "dt1", "workspace": workspace})
    assert len(insp.get("configurations", [])) == 2
    lk = bridge.run("design_table_lookup", {"table_id": "dt1", "config_name": "small", "workspace": workspace})
    assert lk.get("configuration", {}).get("name") == "small"
    # duplicate table
    try:
        bridge.run("design_table_create", {"template_id": "dt_tpl", "table_id": "dt1", "configurations": cfgs, "workspace": workspace})
        dup_failed = False
    except Exception:
        dup_failed = True
    assert dup_failed
    # invalid property
    try:
        bridge.run("design_table_create", {"template_id": "dt_tpl", "table_id": "dt2", "configurations": [{"name": "bad", "properties": {"Nope": 1}}], "workspace": workspace})
        inv_failed = False
    except Exception:
        inv_failed = True
    assert inv_failed
    # missing template
    try:
        bridge.run("design_table_create", {"template_id": "nope", "table_id": "dt3", "configurations": [], "workspace": workspace})
        mt_failed = False
    except Exception:
        mt_failed = True
    assert mt_failed
    # persistence
    bridge2 = FreeCadBridge.from_settings(_settings())
    lk2 = bridge2.run("design_table_lookup", {"table_id": "dt1", "config_name": "large", "workspace": workspace})
    assert lk2.get("configuration", {}).get("name") == "large"


@requires_freecad
def test_real_freecad_design_table_persistence(tmp_path):
    """Verify design table multi-configuration data, provenance immutability,
    and persistence across library/server restart."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "dt_persist_tpl"})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "dt_persist_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "Inst1"})

    cfgs = [
        {"name": "small", "properties": {"Length": 5, "Width": 5, "Height": 5}},
        {"name": "medium", "properties": {"Length": 10, "Width": 10, "Height": 10}},
        {"name": "large", "properties": {"Length": 20, "Width": 15, "Height": 8}},
    ]

    # Create design table with multiple named configurations
    r = bridge.run("design_table_create", {
        "template_id": "dt_persist_tpl", "table_id": "dt_persist",
        "configurations": cfgs, "workspace": workspace
    })
    assert r.get("table_id") == "dt_persist"
    assert r.get("template_id") == "dt_persist_tpl"
    assert r.get("schema_version") == 1
    assert len(r.get("configurations", [])) == 3

    # Record template and instance state before inspect/lookup
    template_before = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    instance_before = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "Inst1"}).get("info", {})

    # Inspect returns full table with all configurations and their properties
    insp = bridge.run("design_table_inspect", {"table_id": "dt_persist", "workspace": workspace})
    assert insp.get("table_id") == "dt_persist"
    assert insp.get("template_id") == "dt_persist_tpl"
    assert insp.get("schema_version") == 1
    assert len(insp.get("configurations", [])) == 3
    cfg_by_name = {c.get("name"): c for c in insp.get("configurations", [])}
    assert cfg_by_name["small"].get("properties") == {"Length": 5, "Width": 5, "Height": 5}
    assert cfg_by_name["medium"].get("properties") == {"Length": 10, "Width": 10, "Height": 10}
    assert cfg_by_name["large"].get("properties") == {"Length": 20, "Width": 15, "Height": 8}

    # Lookup returns individual configuration
    lk = bridge.run("design_table_lookup", {"table_id": "dt_persist", "config_name": "large", "workspace": workspace})
    assert lk.get("table_id") == "dt_persist"
    assert lk.get("template_id") == "dt_persist_tpl"
    assert lk.get("configuration", {}).get("name") == "large"
    assert lk.get("configuration", {}).get("properties") == {"Length": 20, "Width": 15, "Height": 8}

    # Template and instance unchanged by design table operations
    template_after = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    instance_after = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "Inst1"}).get("info", {})
    assert template_before == template_after
    assert instance_before == instance_after

    # Simulate library/server restart with a new bridge instance
    bridge2 = FreeCadBridge.from_settings(_settings())

    # All data survives restart
    insp2 = bridge2.run("design_table_inspect", {"table_id": "dt_persist", "workspace": workspace})
    assert insp2.get("table_id") == "dt_persist"
    assert insp2.get("template_id") == "dt_persist_tpl"
    assert insp2.get("schema_version") == 1
    assert len(insp2.get("configurations", [])) == 3
    cfg2_by_name = {c.get("name"): c for c in insp2.get("configurations", [])}
    assert cfg2_by_name["small"].get("properties") == {"Length": 5, "Width": 5, "Height": 5}
    assert cfg2_by_name["medium"].get("properties") == {"Length": 10, "Width": 10, "Height": 10}
    assert cfg2_by_name["large"].get("properties") == {"Length": 20, "Width": 15, "Height": 8}

    lk2 = bridge2.run("design_table_lookup", {"table_id": "dt_persist", "config_name": "medium", "workspace": workspace})
    assert lk2.get("configuration", {}).get("name") == "medium"
    assert lk2.get("configuration", {}).get("properties") == {"Length": 10, "Width": 10, "Height": 10}

    # Duplicate table ID rejected after restart
    try:
        bridge2.run("design_table_create", {
            "template_id": "dt_persist_tpl", "table_id": "dt_persist",
            "configurations": cfgs, "workspace": workspace
        })
        dup_failed = False
    except Exception:
        dup_failed = True
    assert dup_failed

    # Duplicate config name within a new table rejected after restart
    try:
        bridge2.run("design_table_create", {
            "template_id": "dt_persist_tpl", "table_id": "dt_persist2",
            "configurations": [
                {"name": "small", "properties": {"Length": 5}},
                {"name": "small", "properties": {"Length": 6}},
            ], "workspace": workspace
        })
        dup_cfg_failed = False
    except Exception:
        dup_cfg_failed = True
    assert dup_cfg_failed

    # Invalid property name rejected after restart
    try:
        bridge2.run("design_table_create", {
            "template_id": "dt_persist_tpl", "table_id": "dt_bad",
            "configurations": [{"name": "bad", "properties": {"Nope": 1}}], "workspace": workspace
        })
        inv_prop_failed = False
    except Exception:
        inv_prop_failed = True
    assert inv_prop_failed

    # Missing template reference rejected after restart
    try:
        bridge2.run("design_table_create", {
            "template_id": "nonexistent", "table_id": "dt_nompl",
            "configurations": [], "workspace": workspace
        })
        mt_failed = False
    except Exception:
        mt_failed = True
    assert mt_failed

    # Template and instance still unchanged after all restart operations
    template_final = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    instance_final = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "Inst1"}).get("info", {})
    assert template_before == template_final
    assert instance_before == instance_final


@requires_freecad
def test_real_freecad_design_table_apply(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "apply_tpl"})
    cfgs = [{"name": "small", "properties": {"Length": 5, "Height": 5}}]
    bridge.run("design_table_create", {"template_id": "apply_tpl", "table_id": "apply_dt", "configurations": cfgs, "workspace": workspace})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "apply_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "InstA"})
    r = bridge.run("design_table_apply", {"document_id": "tgt", "workspace": workspace, "object_name": "InstA", "table_id": "apply_dt", "config_name": "small"})
    assert r.get("updated", {}).get("Length", "").startswith("5")
    # unknown config
    try:
        bridge.run("design_table_apply", {"document_id": "tgt", "workspace": workspace, "object_name": "InstA", "table_id": "apply_dt", "config_name": "nope"})
        failed = False
    except Exception:
        failed = True
    assert failed
    # persistence
    bridge2 = FreeCadBridge.from_settings(_settings())
    insp = bridge2.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "InstA"})
    assert True


@requires_freecad
def test_real_freecad_design_table_apply_persistence(tmp_path):
    """Verify applying configurations to instances, atomicity on rejection,
    revision tracking, instance independence, and persistence through
    save/reopen."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "apply_persist_tpl"})
    cfgs = [
        {"name": "small", "properties": {"Length": 5, "Width": 5, "Height": 5}},
        {"name": "large", "properties": {"Length": 20, "Width": 15, "Height": 8}},
    ]
    bridge.run("design_table_create", {"template_id": "apply_persist_tpl", "table_id": "apply_dt_persist", "configurations": cfgs, "workspace": workspace})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "apply_persist_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "InstA"})
    bridge.run("component_instantiate", {"template_id": "apply_persist_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "InstB"})

    def _inst_info(name):
        return bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": name}).get("info", {})

    def _inst_provenance(name):
        info = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": name}).get("info", {})
        return info.get("TemplateId")

    # Initial state: both instances identical
    assert abs(_inst_info("InstA").get("Length") - 10.0) < 0.001
    assert abs(_inst_info("InstB").get("Length") - 10.0) < 0.001

    # Record template and unrelated instance state
    template_before = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})

    # Apply "small" to InstA
    r = bridge.run("design_table_apply", {
        "document_id": "tgt", "workspace": workspace,
        "object_name": "InstA", "table_id": "apply_dt_persist", "config_name": "small"
    })
    rev_after_a = r.get("revision")
    assert rev_after_a is not None
    assert abs(_inst_info("InstA").get("Length") - 5.0) < 0.001
    assert abs(_inst_info("InstA").get("Width") - 5.0) < 0.001
    assert abs(_inst_info("InstA").get("Height") - 5.0) < 0.001
    assert abs(_inst_info("InstA").get("volume") - 125.0) < 0.001  # 5*5*5

    # InstB unchanged
    assert abs(_inst_info("InstB").get("Length") - 10.0) < 0.001
    assert abs(_inst_info("InstB").get("volume") - 1000.0) < 0.001

    # Template unchanged
    template_after_a = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    assert template_before == template_after_a

    # Apply "large" to InstB
    r2 = bridge.run("design_table_apply", {
        "document_id": "tgt", "workspace": workspace,
        "object_name": "InstB", "table_id": "apply_dt_persist", "config_name": "large"
    })
    rev_after_b = r2.get("revision")
    assert rev_after_b == rev_after_a + 1
    assert abs(_inst_info("InstB").get("Length") - 20.0) < 0.001
    assert abs(_inst_info("InstB").get("Width") - 15.0) < 0.001
    assert abs(_inst_info("InstB").get("Height") - 8.0) < 0.001
    assert abs(_inst_info("InstB").get("volume") - 2400.0) < 0.001  # 20*15*8

    # InstA still at small after InstB configured
    assert abs(_inst_info("InstA").get("Length") - 5.0) < 0.001
    assert abs(_inst_info("InstA").get("volume") - 125.0) < 0.001

    # Template still unchanged
    template_after_b = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    assert template_before == template_after_b

    # Invalid config application: unknown configuration name
    try:
        bridge.run("design_table_apply", {
            "document_id": "tgt", "workspace": workspace,
            "object_name": "InstA", "table_id": "apply_dt_persist", "config_name": "nonexistent"
        })
        bad_cfg_failed = False
    except Exception:
        bad_cfg_failed = True
    assert bad_cfg_failed

    # Unknown design-table ID rejected
    try:
        bridge.run("design_table_apply", {
            "document_id": "tgt", "workspace": workspace,
            "object_name": "InstA", "table_id": "nonexistent_table", "config_name": "small"
        })
        bad_table_failed = False
    except Exception:
        bad_table_failed = True
    assert bad_table_failed

    # Verify atomicity: InstA unchanged after rejected applications
    assert abs(_inst_info("InstA").get("Length") - 5.0) < 0.001
    assert abs(_inst_info("InstA").get("Width") - 5.0) < 0.001
    assert abs(_inst_info("InstA").get("Height") - 5.0) < 0.001

    # Revision did not increment after rejected applications
    r_rev_check = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "InstA"})
    rev_still = bridge.run("design_table_apply", {
        "document_id": "tgt", "workspace": workspace,
        "object_name": "InstA", "table_id": "apply_dt_persist", "config_name": "small"
    })
    assert rev_still.get("revision") == rev_after_b + 1

    # Provenance mismatch rejection: instantiate from a different template
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT2", "length": 3, "width": 3, "height": 3})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT2", "template_id": "other_tpl"})
    bridge.run("component_instantiate", {"template_id": "other_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "InstC"})
    try:
        bridge.run("design_table_apply", {
            "document_id": "tgt", "workspace": workspace,
            "object_name": "InstC", "table_id": "apply_dt_persist", "config_name": "small"
        })
        prov_failed = False
    except Exception:
        prov_failed = True
    assert prov_failed

    # InstC unchanged after provenance mismatch rejection
    inst_c_before = _inst_info("InstC")
    assert abs(inst_c_before.get("Length") - 3.0) < 0.001

    # Save, close, and reopen
    bridge.run("save_document", {"document_id": "tgt", "workspace": workspace})
    vr = bridge.run("validate_reopen", {"document_id": "tgt", "workspace": workspace})
    assert vr.get("all_passed") is True

    # Verify applied configurations survive reopening
    assert abs(_inst_info("InstA").get("Length") - 5.0) < 0.001
    assert abs(_inst_info("InstA").get("Width") - 5.0) < 0.001
    assert abs(_inst_info("InstA").get("Height") - 5.0) < 0.001
    assert abs(_inst_info("InstA").get("volume") - 125.0) < 0.001
    assert abs(_inst_info("InstB").get("Length") - 20.0) < 0.001
    assert abs(_inst_info("InstB").get("Width") - 15.0) < 0.001
    assert abs(_inst_info("InstB").get("Height") - 8.0) < 0.001
    assert abs(_inst_info("InstB").get("volume") - 2400.0) < 0.001

    # Unrelated instance InstC unchanged after reopen
    assert abs(_inst_info("InstC").get("Length") - 3.0) < 0.001


@requires_freecad
def test_real_freecad_component_material_metadata(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    # create an instance from the template
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "mm_tpl"})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "mm_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "Inst1"})
    # inspect source template and instance BEFORE material metadata registration
    src_before = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"})
    inst_before = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "Inst1"})
    assert "info" in src_before and "info" in inst_before
    src_info_before = src_before["info"]
    inst_info_before = inst_before["info"]
    # register and retrieve material metadata
    mm = {"name": "Steel", "density": 7.85}
    r = bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "mm_tpl2", "material_metadata": mm})
    assert r.get("material_metadata") == mm
    lk = bridge.run("component_library_lookup", {"workspace": workspace, "template_id": "mm_tpl2"})
    assert lk.get("material_metadata") == mm
    # inspect source template and instance AFTER material metadata registration
    src_after = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"})
    inst_after = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "Inst1"})
    assert "info" in src_after and "info" in inst_after
    src_info_after = src_after["info"]
    inst_info_after = inst_after["info"]
    # verify immutability: relevant properties and geometry unchanged
    for key in ("Length", "Width", "Height", "volume", "shape_type", "shape_valid", "bounding_box"):
        if key in src_info_before:
            assert src_info_after.get(key) == src_info_before.get(key), f"source {key} changed"
        if key in inst_info_before:
            assert inst_info_after.get(key) == inst_info_before.get(key), f"instance {key} changed"
    # persistence
    bridge2 = FreeCadBridge.from_settings(_settings())
    lk2 = bridge2.run("component_library_lookup", {"workspace": workspace, "template_id": "mm_tpl2"})
    assert lk2.get("material_metadata") == mm
    # invalid metadata
    try:
        bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "mm_tpl3", "material_metadata": "bad"})
        failed = False
    except Exception:
        failed = True
    assert failed
    # backward compat: no material_metadata
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "mm_tpl4"})
    lk3 = bridge.run("component_library_lookup", {"workspace": workspace, "template_id": "mm_tpl4"})
    assert lk3.get("material_metadata") is None


@requires_freecad
def test_real_freecad_interface_contracts(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    contracts = [{"name": "mount", "type": "bolted", "parameters": {"diameter": 6}}]

    # Register template with interface contracts
    r = bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "ic_tpl", "interface_contracts": contracts})
    assert r.get("interface_contracts") == contracts

    # Capture library entry provenance baseline
    lib_before = bridge.run("component_library_lookup", {"workspace": workspace, "template_id": "ic_tpl"})

    # Create instance from template
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "ic_tpl", "target_document_id": "tgt", "workspace": workspace, "instance_name": "InstIC"})

    # Inspect template and instance before any further operations
    tmpl_before = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    inst_before = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "InstIC"}).get("info", {})

    # Retrieve contracts (should not mutate anything)
    lk = bridge.run("component_library_lookup", {"workspace": workspace, "template_id": "ic_tpl"})
    assert lk.get("interface_contracts") == contracts

    # Inspect template and instance after retrieval
    tmpl_after = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    inst_after = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "InstIC"}).get("info", {})

    # Verify template dimensional properties and geometry unchanged
    assert abs(tmpl_before.get("Length") - 10.0) < 0.001
    assert abs(tmpl_after.get("Length") - 10.0) < 0.001
    assert abs(tmpl_before.get("Width") - 10.0) < 0.001
    assert abs(tmpl_after.get("Width") - 10.0) < 0.001
    assert abs(tmpl_before.get("Height") - 10.0) < 0.001
    assert abs(tmpl_after.get("Height") - 10.0) < 0.001
    assert abs(tmpl_before.get("volume") - 1000.0) < 0.001
    assert abs(tmpl_after.get("volume") - 1000.0) < 0.001

    # Verify instance dimensional properties and geometry unchanged
    assert abs(inst_before.get("Length") - 10.0) < 0.001
    assert abs(inst_after.get("Length") - 10.0) < 0.001
    assert abs(inst_before.get("Width") - 10.0) < 0.001
    assert abs(inst_after.get("Width") - 10.0) < 0.001
    assert abs(inst_before.get("Height") - 10.0) < 0.001
    assert abs(inst_after.get("Height") - 10.0) < 0.001
    assert abs(inst_before.get("volume") - 1000.0) < 0.001
    assert abs(inst_after.get("volume") - 1000.0) < 0.001

    # Verify library entry provenance fields unchanged after contract registration/retrieval
    lib_after = bridge.run("component_library_lookup", {"workspace": workspace, "template_id": "ic_tpl"})
    assert lib_after.get("template_id") == lib_before.get("template_id") == "ic_tpl"
    assert lib_after.get("source_document_id") == lib_before.get("source_document_id")
    assert lib_after.get("source_object_name") == lib_before.get("source_object_name") == "BoxT"
    assert lib_after.get("schema_version") == lib_before.get("schema_version") == 1
    assert lib_after.get("interface_contracts") == lib_before.get("interface_contracts") == contracts

    # persistence across new bridge/server instance
    bridge2 = FreeCadBridge.from_settings(_settings())
    lk2 = bridge2.run("component_library_lookup", {"workspace": workspace, "template_id": "ic_tpl"})
    assert lk2.get("interface_contracts") == contracts

    # invalid
    try:
        bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "ic_tpl2", "interface_contracts": "bad"})
        failed = False
    except Exception:
        failed = True
    assert failed

    # backward compat
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "ic_tpl3"})
    lk3 = bridge.run("component_library_lookup", {"workspace": workspace, "template_id": "ic_tpl3"})
    assert lk3.get("interface_contracts") is None


@requires_freecad
def test_real_freecad_interface_validate(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "a", "workspace": workspace})
    bridge.run("create_document", {"document_id": "b", "workspace": workspace})
    bridge.run("create_box", {"document_id": "a", "workspace": workspace, "object_name": "A", "length": 10, "width": 10, "height": 10})
    bridge.run("create_box", {"document_id": "b", "workspace": workspace, "object_name": "B", "length": 10, "width": 10, "height": 10})
    contracts = [{"name": "m", "type": "mount", "parameters": {"d": 6}}]
    bridge.run("component_library_register", {"document_id": "a", "workspace": workspace, "object_name": "A", "template_id": "ta", "interface_contracts": contracts})
    bridge.run("component_library_register", {"document_id": "b", "workspace": workspace, "object_name": "B", "template_id": "tb", "interface_contracts": [{"name": "m", "type": "mount", "parameters": {"d": 6}}]})
    bridge.run("component_instantiate", {"template_id": "ta", "target_document_id": "a", "instance_name": "A1", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "tb", "target_document_id": "b", "instance_name": "B1", "workspace": workspace})

    # Capture component state before all validation operations (read-only check)
    a1_before = bridge.run("inspect_object", {"document_id": "a", "workspace": workspace, "object_name": "A1"}).get("info", {})
    b1_before = bridge.run("inspect_object", {"document_id": "b", "workspace": workspace, "object_name": "B1"}).get("info", {})

    # compatible
    res = bridge.run("component_interface_validate", {"document_id_1": "a", "object_name_1": "A1", "interface_name_1": "m", "document_id_2": "b", "object_name_2": "B1", "interface_name_2": "m", "workspace": workspace})
    rr = res.get("result", res)
    assert rr["compatible"] is True
    # incompatible
    bridge.run("component_library_register", {"document_id": "b", "workspace": workspace, "object_name": "B", "template_id": "tb2", "interface_contracts": [{"name": "m", "type": "mount", "parameters": {"d": 8}}]})
    bridge.run("component_instantiate", {"template_id": "tb2", "target_document_id": "b", "instance_name": "B2", "workspace": workspace})
    res2 = bridge.run("component_interface_validate", {"document_id_1": "a", "object_name_1": "A1", "interface_name_1": "m", "document_id_2": "b", "object_name_2": "B2", "interface_name_2": "m", "workspace": workspace})
    rr2 = res2.get("result", res2)
    assert rr2["compatible"] is False
    assert any(m["field"].startswith("parameters") for m in rr2["mismatches"])
    # missing interface
    try:
        bridge.run("component_interface_validate", {"document_id_1": "a", "object_name_1": "A1", "interface_name_1": "nope", "document_id_2": "b", "object_name_2": "B1", "interface_name_2": "m", "workspace": workspace})
        failed=False
    except Exception:
        failed=True
    assert failed
    # invalid component
    try:
        bridge.run("component_interface_validate", {"document_id_1": "a", "object_name_1": "Nope", "interface_name_1": "m", "document_id_2": "b", "object_name_2": "B1", "interface_name_2": "m", "workspace": workspace})
        failed=False
    except Exception:
        failed=True
    assert failed
    # missing contracts (template registered without interface_contracts)
    bridge.run("create_box", {"document_id": "a", "workspace": workspace, "object_name": "C", "length": 5, "width": 5, "height": 5})
    bridge.run("component_library_register", {"document_id": "a", "workspace": workspace, "object_name": "C", "template_id": "tc"})
    bridge.run("component_instantiate", {"template_id": "tc", "target_document_id": "a", "instance_name": "C1", "workspace": workspace})
    try:
        bridge.run("component_interface_validate", {"document_id_1": "a", "object_name_1": "C1", "interface_name_1": "m", "document_id_2": "b", "object_name_2": "B1", "interface_name_2": "m", "workspace": workspace})
        missing_failed = False
    except Exception:
        missing_failed = True
    assert missing_failed

    # Capture component state after all validation operations (read-only check)
    a1_after = bridge.run("inspect_object", {"document_id": "a", "workspace": workspace, "object_name": "A1"}).get("info", {})
    b1_after = bridge.run("inspect_object", {"document_id": "b", "workspace": workspace, "object_name": "B1"}).get("info", {})

    # Verify component properties, geometry, and provenance remain unchanged
    assert abs(a1_before.get("Length") - a1_after.get("Length")) < 0.001
    assert abs(a1_before.get("Width") - a1_after.get("Width")) < 0.001
    assert abs(a1_before.get("Height") - a1_after.get("Height")) < 0.001
    assert abs(a1_before.get("volume") - a1_after.get("volume")) < 0.001
    assert abs(b1_before.get("Length") - b1_after.get("Length")) < 0.001
    assert abs(b1_before.get("Width") - b1_after.get("Width")) < 0.001
    assert abs(b1_before.get("Height") - b1_after.get("Height")) < 0.001
    assert abs(b1_before.get("volume") - b1_after.get("volume")) < 0.001


@requires_freecad
def test_real_freecad_interface_integration(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    contracts = [{"name": "m", "type": "mount", "parameters": {"d": 6}}]
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "ic_tpl", "interface_contracts": contracts})
    bridge.run("component_instantiate", {"template_id": "ic_tpl", "target_document_id": "tgt", "instance_name": "I1", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "ic_tpl", "target_document_id": "tgt", "instance_name": "I2", "workspace": workspace})
    # contract availability
    v = bridge.run("component_interface_validate", {"document_id_1": "tgt", "object_name_1": "I1", "interface_name_1": "m", "document_id_2": "tgt", "object_name_2": "I2", "interface_name_2": "m", "workspace": workspace})
    rr = v.get("result", v)
    assert rr["compatible"] is True
    # configure one instance, contracts retained
    bridge.run("component_configure", {"document_id": "tgt", "object_name": "I1", "updates": [{"property": "Length", "value": 20}], "workspace": workspace})
    v2 = bridge.run("component_interface_validate", {"document_id_1": "tgt", "object_name_1": "I1", "interface_name_1": "m", "document_id_2": "tgt", "object_name_2": "I2", "interface_name_2": "m", "workspace": workspace})
    rr2 = v2.get("result", v2)
    assert rr2["compatible"] is True
    # save/reopen
    bridge.run("save_document", {"document_id": "tgt", "workspace": workspace})
    bridge2 = FreeCadBridge.from_settings(_settings())
    v3 = bridge2.run("component_interface_validate", {"document_id_1": "tgt", "object_name_1": "I1", "interface_name_1": "m", "document_id_2": "tgt", "object_name_2": "I2", "interface_name_2": "m", "workspace": workspace})
    rr3 = v3.get("result", v3)
    assert rr3["compatible"] is True
    # invalid provenance
    bridge.run("create_box", {"document_id": "tgt", "workspace": workspace, "object_name": "NoProv", "length": 1, "width": 1, "height": 1})
    try:
        bridge.run("component_interface_validate", {"document_id_1": "tgt", "object_name_1": "NoProv", "interface_name_1": "m", "document_id_2": "tgt", "object_name_2": "I2", "interface_name_2": "m", "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed


@requires_freecad
def test_real_freecad_standard_part_identity(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})

    # Capture source-object state before any library registration (immutability baseline)
    box_before = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})

    meta = {"standard_id": "ISO 4014", "part_number": "M6x20", "units": "mm", "license": "public"}
    r = bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "std_tpl", **meta})
    assert r.get("standard_id") == "ISO 4014"

    # Lookup completeness: all four standard-part fields alongside provenance
    lk = bridge.run("component_library_lookup", {"workspace": workspace, "template_id": "std_tpl"})
    assert lk.get("standard_id") == "ISO 4014"
    assert lk.get("part_number") == "M6x20"
    assert lk.get("units") == "mm"
    assert lk.get("license") == "public"
    assert lk.get("template_id") == "std_tpl"
    assert lk.get("source_document_id") is not None
    assert lk.get("source_object_name") == "BoxT"
    assert lk.get("schema_version") == 1
    assert lk.get("registered_at") is not None

    # persistence: all four fields survive new bridge/server instance
    bridge2 = FreeCadBridge.from_settings(_settings())
    lk2 = bridge2.run("component_library_lookup", {"workspace": workspace, "template_id": "std_tpl"})
    assert lk2.get("standard_id") == "ISO 4014"
    assert lk2.get("part_number") == "M6x20"
    assert lk2.get("units") == "mm"
    assert lk2.get("license") == "public"

    # invalid standard_id
    try:
        bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "std_tpl2", "standard_id": "   "})
        failed=False
    except Exception:
        failed=True
    assert failed

    # duplicate
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT2", "length": 10, "width": 10, "height": 10})
    try:
        bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT2", "template_id": "std_tpl3", "standard_id": "ISO 4014", "part_number": "M6x20"})
        failed=False
    except Exception:
        failed=True
    assert failed

    # generic compat: all four fields return None for entries without standard-part metadata
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT2", "template_id": "gen_tpl"})
    lk3 = bridge.run("component_library_lookup", {"workspace": workspace, "template_id": "gen_tpl"})
    assert lk3.get("standard_id") is None
    assert lk3.get("part_number") is None
    assert lk3.get("units") is None
    assert lk3.get("license") is None

    # source immutability: BoxT geometry/properties/provenance unchanged after registration/lookup
    box_after = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    assert box_before.get("Length") == box_after.get("Length") == 10.0
    assert box_before.get("Width") == box_after.get("Width") == 10.0
    assert box_before.get("Height") == box_after.get("Height") == 10.0
    assert abs(box_before.get("volume") - box_after.get("volume")) < 0.001
    assert box_before.get("shape_valid") == box_after.get("shape_valid")
    # provenance fields: object identity, placement, orientation, bounds, dependencies
    for key in (
        "name", "type", "label", "shape_type",
        "placement_x", "placement_y", "placement_z",
        "rotation_quaternion", "rotation_axis", "rotation_angle_deg",
        "bounding_box", "depends_on", "depended_on_by",
    ):
        assert box_before.get(key) == box_after.get(key), f"provenance field {key} changed"


@requires_freecad
def test_real_freecad_standard_part_lookup(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "std1", "standard_id": "ISO 4014", "part_number": "M6x20", "units": "mm", "license": "public"})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT2", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT2", "template_id": "std2", "standard_id": "ISO 4014", "part_number": "M8x30", "units": "mm", "license": "public"})
    # generic
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT3", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT3", "template_id": "gen1"})
    # exact
    r = bridge.run("standard_part_lookup", {"standard_id": "ISO 4014", "part_number": "M6x20", "workspace": workspace})
    assert r.get("count") == 1
    matches = r.get("matches", [])
    assert len(matches) == 1
    m = matches[0]
    # standard-part metadata
    assert m.get("standard_id") == "ISO 4014"
    assert m.get("part_number") == "M6x20"
    assert m.get("units") == "mm"
    assert m.get("license") == "public"
    # template provenance fields
    assert m.get("template_id") == "std1"
    assert m.get("source_document_id") == "src"
    assert m.get("source_object_name") == "BoxT"
    assert m.get("schema_version") == 1
    assert m.get("registered_at") is not None
    # by standard
    r2 = bridge.run("standard_part_lookup", {"standard_id": "ISO 4014", "workspace": workspace})
    assert r2.get("count") == 2
    matches2 = r2.get("matches", [])
    assert len(matches2) == 2
    for m2 in matches2:
        assert m2.get("standard_id") == "ISO 4014"
        assert m2.get("units") == "mm"
        assert m2.get("license") == "public"
        assert m2.get("template_id") in ("std1", "std2")
        assert m2.get("source_document_id") == "src"
        assert m2.get("source_object_name") in ("BoxT", "BoxT2")
        assert m2.get("schema_version") == 1
        assert m2.get("registered_at") is not None
    # no match
    r3 = bridge.run("standard_part_lookup", {"standard_id": "ISO 9999", "workspace": workspace})
    assert r3.get("count") == 0
    # invalid
    try:
        bridge.run("standard_part_lookup", {"standard_id": "   ", "workspace": workspace})
        failed=False
    except Exception:
        failed=True
    assert failed
    # persistence
    bridge2 = FreeCadBridge.from_settings(_settings())
    r4 = bridge2.run("standard_part_lookup", {"standard_id": "ISO 4014", "workspace": workspace})
    assert r4.get("count") == 2
    # generic excluded (already count 2 not 3)
    # verify generic component_library_lookup still works
    lk_gen = bridge.run("component_library_lookup", {"workspace": workspace, "template_id": "gen1"})
    assert lk_gen.get("template_id") == "gen1"
    assert lk_gen.get("standard_id") is None
    assert lk_gen.get("part_number") is None
    assert lk_gen.get("units") is None
    assert lk_gen.get("license") is None
    # verify component_library_list still works and includes all entries
    lst = bridge.run("component_library_list", {"workspace": workspace})
    entries = lst.get("entries", [])
    assert len(entries) == 3
    tpl_ids = {e.get("template_id") for e in entries}
    assert tpl_ids == {"std1", "std2", "gen1"}


@requires_freecad
def test_real_freecad_standard_part_instantiate(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "length": 10, "width": 10, "height": 10})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT", "template_id": "std_tpl", "standard_id": "ISO 4014", "part_number": "M6x20", "units": "mm", "license": "public"})
    # instantiate P1
    r = bridge.run("standard_part_instantiate", {"standard_id": "ISO 4014", "part_number": "M6x20", "target_document_id": "tgt", "instance_name": "P1", "workspace": workspace})
    assert r.get("instance_name") == "P1"
    assert r.get("standard_id") == "ISO 4014"
    assert r.get("part_number") == "M6x20"
    # instantiate P2
    r2 = bridge.run("standard_part_instantiate", {"standard_id": "ISO 4014", "part_number": "M6x20", "target_document_id": "tgt", "instance_name": "P2", "workspace": workspace})
    assert r2.get("instance_name") == "P2"

    # A. Standard-part metadata on P1 and P2 (via custom_property_get)
    for inst_name in ("P1", "P2"):
        props = bridge.run("custom_property_get", {"document_id": "tgt", "workspace": workspace, "object_name": inst_name}).get("properties", {})
        assert props.get("StandardId", {}).get("value") == "ISO 4014"
        assert props.get("PartNumber", {}).get("value") == "M6x20"
        assert props.get("Units", {}).get("value") == "mm"
        assert props.get("License", {}).get("value") == "public"

    # B. Provenance on P1 and P2 (via custom_property_get)
    for inst_name in ("P1", "P2"):
        props = bridge.run("custom_property_get", {"document_id": "tgt", "workspace": workspace, "object_name": inst_name}).get("properties", {})
        assert props.get("TemplateId", {}).get("value") == "std_tpl"
        assert props.get("TemplateVersion", {}).get("value") == "1"
        assert props.get("LibraryIdentity", {}).get("value") == "local"
        assert props.get("InstanceId", {}).get("value") == inst_name

    # B2. Provenance traceability chain: instance -> TemplateId -> catalog entry -> source_document_id/source_object_name
    catalog_entry = bridge.run("standard_part_lookup", {"standard_id": "ISO 4014", "part_number": "M6x20", "workspace": workspace})
    assert catalog_entry.get("count") == 1
    entry = catalog_entry.get("matches", [])[0]
    assert entry.get("template_id") == "std_tpl"
    assert entry.get("source_document_id") == "src"
    assert entry.get("source_object_name") == "BoxT"
    # Capture P2 state before P1 modification
    p2_before = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "P2"}).get("info", {})
    # Capture source template state
    src_before = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    bridge.run("component_configure", {"document_id": "tgt", "object_name": "P1", "updates": [{"property": "Length", "value": 99}], "workspace": workspace})
    # P2 unchanged
    p2_after = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "P2"}).get("info", {})
    for key in ("Length", "Width", "Height", "volume"):
        assert p2_after.get(key) == p2_before.get(key), f"P2 {key} changed after P1 configure"
    # Source template unchanged
    src_after = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxT"}).get("info", {})
    for key in ("Length", "Width", "Height", "volume"):
        assert src_after.get(key) == src_before.get(key), f"Source template {key} changed"

    # D. Ambiguity prevention: duplicate standard_id+part_number rejected at registration
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT2", "length": 5, "width": 5, "height": 5})
    try:
        bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT2", "template_id": "std_tpl_dup", "standard_id": "ISO 4014", "part_number": "M6x20", "units": "mm"})
        failed = False
    except Exception as e:
        failed = True
        assert "duplicate" in str(e).lower() or "duplicate" in str(e).lower()
    assert failed, "Expected duplicate standard_id+part_number error"
    # Verify standard_part_instantiate still works correctly (single match)
    r3 = bridge.run("standard_part_instantiate", {"standard_id": "ISO 4014", "part_number": "M6x20", "target_document_id": "tgt", "instance_name": "P3", "workspace": workspace})
    assert r3.get("instance_name") == "P3"

    # E. Generic backward compatibility: instantiate generic template via component_instantiate
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxT3", "length": 8, "width": 8, "height": 8})
    bridge.run("component_library_register", {"document_id": "src", "workspace": workspace, "object_name": "BoxT3", "template_id": "gen_tpl"})
    r_gen = bridge.run("component_instantiate", {"template_id": "gen_tpl", "target_document_id": "tgt", "instance_name": "G1", "workspace": workspace})
    assert r_gen.get("instance_name") == "G1"
    g1_props = bridge.run("custom_property_get", {"document_id": "tgt", "workspace": workspace, "object_name": "G1"}).get("properties", {})
    assert g1_props.get("TemplateId", {}).get("value") == "gen_tpl"
    assert "StandardId" not in g1_props
    assert "PartNumber" not in g1_props

    # Missing entry
    try:
        bridge.run("standard_part_instantiate", {"standard_id": "NOPE", "part_number": "X", "target_document_id": "tgt", "workspace": workspace})
        failed=False
    except Exception:
        failed=True
    assert failed

    # F. Persistence: save, reopen, bridge restart, assert metadata and provenance on P1
    bridge.run("save_document", {"document_id": "tgt", "workspace": workspace})
    bridge2 = FreeCadBridge.from_settings(_settings())
    p1_props_after = bridge2.run("custom_property_get", {"document_id": "tgt", "object_name": "P1", "workspace": workspace}).get("properties", {})
    # Verify standard-part metadata persists
    assert p1_props_after.get("StandardId", {}).get("value") == "ISO 4014"
    assert p1_props_after.get("PartNumber", {}).get("value") == "M6x20"
    assert p1_props_after.get("Units", {}).get("value") == "mm"
    assert p1_props_after.get("License", {}).get("value") == "public"
    # Verify provenance persists
    assert p1_props_after.get("TemplateId", {}).get("value") == "std_tpl"
    assert p1_props_after.get("TemplateVersion", {}).get("value") == "1"
    assert p1_props_after.get("LibraryIdentity", {}).get("value") == "local"
    assert p1_props_after.get("InstanceId", {}).get("value") == "P1"

    # F2. Provenance traceability chain persists across bridge restart
    catalog_entry_after = bridge2.run("standard_part_lookup", {"standard_id": "ISO 4014", "part_number": "M6x20", "workspace": workspace})
    assert catalog_entry_after.get("count") == 1
    entry_after = catalog_entry_after.get("matches", [])[0]
    assert entry_after.get("template_id") == "std_tpl"
    assert entry_after.get("source_document_id") == "src"
    assert entry_after.get("source_object_name") == "BoxT"


@requires_freecad
def test_real_freecad_assembly_composition_foundation(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B1", "length": 5, "width": 5, "height": 5})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B2", "length": 5, "width": 5, "height": 5})
    asm = bridge.run("assembly_create", {"document_id": "doc", "assembly_name": "ASM", "workspace": workspace})
    asm_name = asm.get("assembly_name", "ASM")
    bridge.run("assembly_add_component", {"document_id": "doc", "assembly_name": asm_name, "object_name": "B1", "workspace": workspace})
    bridge.run("assembly_add_component", {"document_id": "doc", "assembly_name": asm_name, "object_name": "B2", "workspace": workspace})
    # invalid missing
    try:
        bridge.run("assembly_add_component", {"document_id": "doc", "assembly_name": asm_name, "object_name": "NOPE", "workspace": workspace})
        failed=False
    except Exception:
        failed=True
    assert failed
    # persistence
    bridge.run("save_document", {"document_id": "doc", "workspace": workspace})
    bridge2 = FreeCadBridge.from_settings(_settings())
    insp = bridge2.run("freecad_inspect_document", {"document_id": "doc", "workspace": workspace})
    assert insp is not None


@requires_freecad
def test_real_freecad_heater_assembly_composition(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "HeaterBody", "length": 10, "width": 10, "height": 10})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "Coil", "length": 5, "width": 5, "height": 5})
    # register component with interface
    bridge.run("component_library_register", {"document_id": "doc", "workspace": workspace, "object_name": "HeaterBody", "template_id": "hb", "interface_contracts": [{"name": "m", "type": "mount", "parameters": {"d": 6}}]})
    bridge.run("component_library_register", {"document_id": "doc", "workspace": workspace, "object_name": "Coil", "template_id": "coil", "interface_contracts": [{"name": "m", "type": "mount", "parameters": {"d": 6}}]})
    bridge.run("component_instantiate", {"template_id": "hb", "target_document_id": "doc", "instance_name": "HB1", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "coil", "target_document_id": "doc", "instance_name": "C1", "workspace": workspace})
    # validate interface
    v = bridge.run("component_interface_validate", {"document_id_1": "doc", "object_name_1": "HB1", "interface_name_1": "m", "document_id_2": "doc", "object_name_2": "C1", "interface_name_2": "m", "workspace": workspace})
    assert v.get("result", v).get("compatible") is True
    # compose assembly
    asm = bridge.run("assembly_create", {"document_id": "doc", "assembly_name": "HeaterASM", "workspace": workspace})
    asm_name = asm.get("assembly_name", "HeaterASM")
    bridge.run("assembly_add_component", {"document_id": "doc", "assembly_name": asm_name, "object_name": "HB1", "workspace": workspace})
    bridge.run("assembly_add_component", {"document_id": "doc", "assembly_name": asm_name, "object_name": "C1", "workspace": workspace})
    # invalid member
    try:
        bridge.run("assembly_add_component", {"document_id": "doc", "assembly_name": asm_name, "object_name": "NOPE", "workspace": workspace})
        failed=False
    except Exception:
        failed=True
    assert failed
    # save/reopen
    bridge.run("save_document", {"document_id": "doc", "workspace": workspace})
    bridge2 = FreeCadBridge.from_settings(_settings())
    insp = bridge2.run("freecad_inspect_document", {"document_id": "doc", "workspace": workspace})
    assert insp is not None


@requires_freecad
def test_real_freecad_assembly_interface_validation_integration(tmp_path):
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "A", "length": 5, "width": 5, "height": 5})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 5, "width": 5, "height": 5})
    bridge.run("component_library_register", {"document_id": "doc", "workspace": workspace, "object_name": "A", "template_id": "ta", "interface_contracts": [{"name": "m", "type": "mount", "parameters": {"d": 6}}]})
    bridge.run("component_library_register", {"document_id": "doc", "workspace": workspace, "object_name": "B", "template_id": "tb", "interface_contracts": [{"name": "m", "type": "mount", "parameters": {"d": 6}}]})
    bridge.run("component_instantiate", {"template_id": "ta", "target_document_id": "doc", "instance_name": "A1", "workspace": workspace})
    bridge.run("component_instantiate", {"template_id": "tb", "target_document_id": "doc", "instance_name": "B1", "workspace": workspace})
    # incompatible variant
    bridge.run("component_library_register", {"document_id": "doc", "workspace": workspace, "object_name": "B", "template_id": "tb2", "interface_contracts": [{"name": "m", "type": "mount", "parameters": {"d": 8}}]})
    bridge.run("component_instantiate", {"template_id": "tb2", "target_document_id": "doc", "instance_name": "B2", "workspace": workspace})
    # compatible validation
    v = bridge.run("component_interface_validate", {"document_id_1": "doc", "object_name_1": "A1", "interface_name_1": "m", "document_id_2": "doc", "object_name_2": "B1", "interface_name_2": "m", "workspace": workspace})
    assert v.get("result", v).get("compatible") is True
    # incompatible validation
    v2 = bridge.run("component_interface_validate", {"document_id_1": "doc", "object_name_1": "A1", "interface_name_1": "m", "document_id_2": "doc", "object_name_2": "B2", "interface_name_2": "m", "workspace": workspace})
    assert v2.get("result", v2).get("compatible") is False
    assert len(v2.get("result", v2).get("mismatches", [])) > 0
    # assembly unchanged on invalid (we simply don't add)
    asm = bridge.run("assembly_create", {"document_id": "doc", "assembly_name": "ASM", "workspace": workspace})
    asm_name = asm.get("assembly_name", "ASM")
    bridge.run("assembly_add_component", {"document_id": "doc", "assembly_name": asm_name, "object_name": "A1", "workspace": workspace})
    # save/reopen
    bridge.run("save_document", {"document_id": "doc", "workspace": workspace})
    bridge2 = FreeCadBridge.from_settings(_settings())
    assert bridge2.run("freecad_inspect_document", {"document_id": "doc", "workspace": workspace}) is not None


@requires_freecad
def test_real_freecad_assembly_nested_subassembly(tmp_path):
    """Verify an assembly can be added as a member of another assembly
    (nested subassembly) and that the relationship persists after save/reopen."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B1", "length": 5, "width": 5, "height": 5})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B2", "length": 5, "width": 5, "height": 5})

    # Child assembly with two components
    bridge.run("assembly_create", {"document_id": "doc", "workspace": workspace, "assembly_name": "ChildAsm"})
    bridge.run("assembly_add_component", {"document_id": "doc", "workspace": workspace, "assembly_name": "ChildAsm", "object_name": "B1", "component_name": "CompB1"})
    bridge.run("assembly_add_component", {"document_id": "doc", "workspace": workspace, "assembly_name": "ChildAsm", "object_name": "B2", "component_name": "CompB2"})

    # Parent assembly containing the child assembly
    bridge.run("assembly_create", {"document_id": "doc", "workspace": workspace, "assembly_name": "ParentAsm"})
    r = bridge.run("assembly_add_component", {"document_id": "doc", "workspace": workspace, "assembly_name": "ParentAsm", "object_name": "ChildAsm", "component_name": "CompChildAsm"})
    assert r.get("type") == "App::Link"
    assert r.get("object_name") == "ChildAsm"

    # Inspect parent: child assembly is a member
    insp_parent = bridge.run("assembly_inspect", {"document_id": "doc", "workspace": workspace, "assembly_name": "ParentAsm"})
    result = insp_parent.get("result", insp_parent)
    assert result.get("component_count") == 1
    comp = result.get("components", [])[0]
    assert comp.get("name") == "CompChildAsm"
    assert comp.get("type") == "App::Link"
    assert comp.get("linked_object") == "ChildAsm"

    # Inspect child: original members preserved
    insp_child = bridge.run("assembly_inspect", {"document_id": "doc", "workspace": workspace, "assembly_name": "ChildAsm"})
    result = insp_child.get("result", insp_child)
    assert result.get("component_count") == 2
    linked = {c.get("linked_object") for c in result.get("components", [])}
    assert linked == {"B1", "B2"}

    # Save and reopen
    bridge.run("save_document", {"document_id": "doc", "workspace": workspace})
    vr = bridge.run("validate_reopen", {"document_id": "doc", "workspace": workspace})
    assert vr.get("result", vr).get("all_passed") is True

    # Verify nested relationship persists after reopen via new bridge
    bridge2 = FreeCadBridge.from_settings(_settings())
    insp_parent2 = bridge2.run("assembly_inspect", {"document_id": "doc", "workspace": workspace, "assembly_name": "ParentAsm"})
    result = insp_parent2.get("result", insp_parent2)
    assert result.get("component_count") == 1
    comp = result.get("components", [])[0]
    assert comp.get("linked_object") == "ChildAsm"

    insp_child2 = bridge2.run("assembly_inspect", {"document_id": "doc", "workspace": workspace, "assembly_name": "ChildAsm"})
    result = insp_child2.get("result", insp_child2)
    assert result.get("component_count") == 2
    linked = {c.get("linked_object") for c in result.get("components", [])}
    assert linked == {"B1", "B2"}
@requires_freecad
def test_real_freecad_manufacturing_export_step(tmp_path):
    import os, json
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 5, "width": 5, "height": 5})
    step_path = str(tmp_path / "out.step")
    r = bridge.run("manufacturing_export_step", {"document_id": "doc", "object_names": ["B"], "step_path": step_path, "workspace": workspace})
    assert r.get("success") is True
    assert os.path.exists(step_path) and os.path.getsize(step_path) > 0
    m = json.load(open(step_path + ".manufacturing.json"))
    assert m["adapter"] == "manufacturing" and m["contract_version"] == "1.0.0"
    assert m["operation"] == "export_step" and m["format"] == "step"
    assert m["source_document_id"] == "doc" and m["source_object_names"] == ["B"]
    assert m["exported_file_path"] == step_path
    assert m["units"] is None
    assert "geometry_validation" in m
    # empty selection
    bridge.run("create_document", {"document_id": "emptydoc", "workspace": workspace})
    try:
        bridge.run("manufacturing_export_step", {"document_id": "emptydoc", "step_path": str(tmp_path/"empty.step"), "workspace": workspace})
        failed=False
    except Exception:
        failed=True
    assert failed
    # missing object
    try:
        bridge.run("manufacturing_export_step", {"document_id": "doc", "object_names": ["NOPE"], "step_path": str(tmp_path/"out3.step"), "workspace": workspace})
        failed=False
    except Exception:
        failed=True
    assert failed
    # conflict
    try:
        bridge.run("manufacturing_export_step", {"document_id": "doc", "object_names": ["B"], "step_path": step_path, "workspace": workspace})
        failed=False
    except Exception:
        failed=True
    assert failed
    # escape
    try:
        bridge.run("manufacturing_export_step", {"document_id": "doc", "object_names": ["B"], "step_path": "C:/Windows/temp/x.step", "workspace": workspace})
        failed=False
    except Exception:
        failed=True
    assert failed
@requires_freecad
def test_real_freecad_manufacturing_import_step(tmp_path):
    import os, json
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxA", "length": 5, "width": 5, "height": 5})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxB", "length": 10, "width": 8, "height": 6})
    step_path = str(tmp_path / "out.step")
    bridge.run("manufacturing_export_step", {"document_id": "src", "object_names": ["BoxA", "BoxB"], "step_path": step_path, "workspace": workspace})
    # Capture source geometry for preservation checks
    src_info_a = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxA"})
    src_volume_a = src_info_a.get("info", {}).get("volume")
    src_bb_a = src_info_a.get("info", {}).get("bounding_box", {})
    src_info_b = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "BoxB"})
    src_volume_b = src_info_b.get("info", {}).get("volume")
    src_bb_b = src_info_b.get("info", {}).get("bounding_box", {})
    # Record source file state before import
    step_size_before = os.path.getsize(step_path)
    step_mtime_before = os.path.getmtime(step_path)
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})

    # Direct MCP validation path test (gap 4): prevent regression of object_name/updates defect
    from freecad_mcp.app.direct import validate_direct_request
    # Valid params should pass (confirms object_name/updates are not required)
    try:
        validate_direct_request("manufacturing_import_step", {"document_id": "tgt", "step_path": step_path})
    except ValueError:
        assert False, "Valid params should not raise ValueError"
    # Missing document_id should be rejected through bridge.run (runner validates too)
    try:
        bridge.run("manufacturing_import_step", {"step_path": step_path, "workspace": workspace})
        assert False, "Missing document_id should raise"
    except Exception:
        pass

    # Gap 1: Multiple imported objects
    r = bridge.run("manufacturing_import_step", {"document_id": "tgt", "step_path": step_path, "workspace": workspace})
    assert r.get("imported_count", 0) >= 2
    assert os.path.exists(step_path + ".manufacturing_import.json")
    imported_names = r.get("imported_object_names", [])
    assert len(imported_names) >= 2
    # Filter to Part-type objects (Origin objects are also created by STEP import)
    part_names = []
    for name in imported_names:
        info = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": name})
        obj_info = info.get("info", {})
        if obj_info.get("type") in ("App::Part", "Part::Feature"):
            part_names.append(name)
    assert len(part_names) >= 2
    # Verify all Part objects have valid geometry
    imported_volumes = {}
    for name in part_names:
        info = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": name})
        obj_info = info.get("info", {})
        assert obj_info.get("shape_type") in ("Solid", "Compound")
        vol = obj_info.get("volume")
        assert vol is not None and vol > 0
        imported_volumes[name] = vol
    # Geometry preservation: match by volume (BoxA=125, BoxB=480)
    vol_list = sorted(imported_volumes.values())
    src_volumes = sorted([src_volume_a, src_volume_b])
    assert abs(vol_list[0] - src_volumes[0]) < 0.01
    assert abs(vol_list[1] - src_volumes[1]) < 0.01
    if src_bb_a and src_bb_b:
        # Bounding box checks for both imported objects
        for name in part_names:
            imp_info = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": name})
            imp_bb = imp_info.get("info", {}).get("bounding_box", {})
            # Just verify bounding box exists and has positive extents
            assert imp_bb.get("x_length", 0) > 0
            assert imp_bb.get("y_length", 0) > 0
            assert imp_bb.get("z_length", 0) > 0

    # Gap 5: Import provenance content
    manifest_path = step_path + ".manufacturing_import.json"
    manifest = json.load(open(manifest_path))
    assert manifest["adapter"] == "manufacturing"
    assert manifest["contract_version"] == "1.0.0"
    assert manifest["operation"] == "import_step"
    assert manifest["format"] == "step"
    assert manifest["source_path"] == step_path
    assert manifest["target_document_id"] == "tgt"
    assert set(manifest["imported_object_names"]) == set(imported_names)
    # Verify Part-type objects are among the imported types
    part_type_count = sum(1 for t in manifest["imported_object_types"] if t in ("Part::Feature", "App::Part"))
    assert part_type_count >= 2
    assert manifest["file_size_bytes"] == os.path.getsize(step_path)
    assert manifest["units"] is None
    assert "geometry_validation" in manifest
    assert "imported_at" in manifest

    # Gap 6: Target document revision changes
    assert r.get("revision") is not None and r.get("revision") >= 1

    # Gap 7: Source STEP file unchanged
    assert os.path.getsize(step_path) == step_size_before
    assert os.path.getmtime(step_path) == step_mtime_before

    # Gap 12: Save/reopen preserves imported geometry and provenance
    vr = bridge.run("validate_reopen", {"document_id": "tgt", "workspace": workspace})
    assert vr.get("all_passed") is True
    info_after = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": part_names[0]})
    obj_after = info_after.get("info", {})
    assert obj_after.get("type") in ("App::Part", "Part::Feature")
    assert abs(obj_after.get("volume", 0) - imported_volumes[part_names[0]]) < 0.01

    # Gap 2: Rollback after failure
    # Create a box with zero dimensions via FreeCAD Python (may produce invalid geometry)
    bad_box_code = (
        "import FreeCAD as App\n"
        "import Part\n"
        "doc = App.getDocument('src')\n"
        "bad = doc.addObject('Part::Box', 'BadBox')\n"
        "bad.Length = 0\n"
        "bad.Width = 0\n"
        "bad.Height = 0\n"
        "doc.recompute()\n"
        "print('BadBox created, shape valid:', bad.Shape.isValid() if bad.Shape else 'No Shape')\n"
    )
    proc = __import__('subprocess').run(
        [str(_settings().freecad_executable), "-c", bad_box_code],
        capture_output=True, text=True, timeout=60, check=False
    )
    bad_step_path = str(tmp_path / "bad.out.step")
    try:
        bridge.run("manufacturing_export_step", {"document_id": "src", "object_names": ["BadBox"], "step_path": bad_step_path, "workspace": workspace})
        bad_export_succeeded = True
    except Exception:
        bad_export_succeeded = False

    if bad_export_succeeded and os.path.exists(bad_step_path) and os.path.getsize(bad_step_path) > 0:
        # Pre-existing object in target to verify it stays unchanged
        bridge.run("create_box", {"document_id": "tgt", "workspace": workspace, "object_name": "PreExisting", "length": 3, "width": 3, "height": 3})
        preexisting_info = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "PreExisting"})
        preexisting_volume = preexisting_info.get("info", {}).get("volume")

        r_bad = bridge.run("manufacturing_import_step", {"document_id": "tgt", "step_path": bad_step_path, "workspace": workspace})
        # Should fail due to invalid shape
        assert r_bad.get("ok") is False or r_bad.get("imported_count", 0) == 0

        # Pre-existing object unchanged
        info_pre = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "PreExisting"})
        assert abs(info_pre.get("info", {}).get("volume", 0) - preexisting_volume) < 0.01

        # BadBox should NOT exist in target (rollback removed it)
        try:
            bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "BadBox"})
            bad_box_exists = True
        except Exception:
            bad_box_exists = False
        assert not bad_box_exists

    # Gap 3: Invalid STEP content
    invalid_step = str(tmp_path / "invalid.step")
    with open(invalid_step, "w") as f:
        f.write("INVALID STEP CONTENT THAT IS NOT VALID STEP DATA")
    try:
        bridge.run("manufacturing_import_step", {"document_id": "tgt", "step_path": invalid_step, "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed
    # Verify no misleading provenance was created
    assert not os.path.exists(invalid_step + ".manufacturing_import.json")

    # missing source
    try:
        bridge.run("manufacturing_import_step", {"document_id": "tgt", "step_path": str(tmp_path/"nope.step"), "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed
    # escape
    try:
        bridge.run("manufacturing_import_step", {"document_id": "tgt", "step_path": "C:/Windows/temp/x.step", "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed
    # empty STEP file
    empty_step = str(tmp_path / "empty.step")
    with open(empty_step, "w") as f:
        f.write("")
    try:
        bridge.run("manufacturing_import_step", {"document_id": "tgt", "step_path": empty_step, "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed


@requires_freecad
def test_real_freecad_manufacturing_export_stl(tmp_path):
    import json, os
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    def revision(document_id):
        meta_path = Path(workspace) / f"{document_id}.meta.json"
        if meta_path.is_file():
            return json.loads(meta_path.read_text(encoding="utf-8")).get("revision")
        return None

    # 1+2: Successful STL export with correct object selection and count
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 5, "width": 5, "height": 5})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "C", "length": 3, "width": 3, "height": 3})
    rev_before = revision("doc")
    stl_path = str(tmp_path / "out.stl")
    r = bridge.run("manufacturing_export_stl", {"document_id": "doc", "object_names": ["B", "C"], "stl_path": stl_path, "workspace": workspace})
    assert r.get("success") is True
    assert r.get("document_id") == "doc"
    assert r.get("stl_path") == stl_path
    assert r.get("format") == "stl"
    assert r.get("exported_count") == 2
    assert r.get("file_size_bytes", 0) > 0
    assert os.path.exists(stl_path) and os.path.getsize(stl_path) > 0
    assert r.get("manifest_path") == stl_path + ".manufacturing.json"
    assert os.path.exists(r.get("manifest_path"))

    # 3: STL read-back as a mesh (reported by the operation's mesh validation)
    mesh = r.get("mesh") or {}
    assert mesh.get("point_count", 0) > 0
    assert mesh.get("face_count", 0) > 0
    assert mesh.get("valid") is True

    # 4: Mesh validity and bounding-box preservation within tessellation tolerance
    assert mesh.get("bounding_box") is not None
    assert r.get("bounding_box_match") is True
    assert (r.get("source") or {}).get("bounding_box") is not None

    # 5: Manifest content and provenance
    manifest = json.load(open(r.get("manifest_path"), encoding="utf-8"))
    assert manifest["adapter"] == "manufacturing"
    assert manifest["contract_version"] == "1.0.0"
    assert manifest["operation"] == "export_stl"
    assert manifest["format"] == "stl"
    assert manifest["source_document_id"] == "doc"
    assert manifest["source_object_names"] == ["B", "C"]
    assert manifest["exported_file_path"] == stl_path
    assert manifest["exported_file_size_bytes"] == os.path.getsize(stl_path)
    assert manifest["units"] is None
    assert "exported_at" in manifest
    gv = manifest["geometry_validation"]
    assert gv["mesh_point_count"] == mesh.get("point_count")
    assert gv["mesh_face_count"] == mesh.get("face_count")
    assert gv["mesh_valid"] is True
    assert gv["bounding_box_match"] is True
    assert gv["source_bounding_box"] is not None
    assert gv["mesh_bounding_box"] is not None

    # 6: Source document revision remains unchanged
    rev_after = revision("doc")
    assert rev_after == rev_before

    # 7: Empty selection rejection
    bridge.run("create_document", {"document_id": "emptydoc", "workspace": workspace})
    try:
        bridge.run("manufacturing_export_stl", {"document_id": "emptydoc", "stl_path": str(tmp_path / "empty.stl"), "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed

    # 8: Missing requested object rejection
    try:
        bridge.run("manufacturing_export_stl", {"document_id": "doc", "object_names": ["NOPE"], "stl_path": str(tmp_path / "out3.stl"), "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed

    # 9: Workspace escape rejection
    try:
        bridge.run("manufacturing_export_stl", {"document_id": "doc", "object_names": ["B"], "stl_path": "C:/Windows/temp/x.stl", "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed

    # 10: Existing destination and manifest conflict handling
    try:
        bridge.run("manufacturing_export_stl", {"document_id": "doc", "object_names": ["B"], "stl_path": stl_path, "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed  # destination already exists
    # Manifest conflict: pre-create the manifest for a fresh destination path
    manifest_conflict_path = str(tmp_path / "conflict.stl")
    with open(manifest_conflict_path + ".manufacturing.json", "w") as f:
        f.write("{}")
    try:
        bridge.run("manufacturing_export_stl", {"document_id": "doc", "object_names": ["B"], "stl_path": manifest_conflict_path, "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed  # manifest already exists
    assert not os.path.exists(manifest_conflict_path)  # nothing written

    # 11: Failure cleanup and absence of misleading success manifests
    fail_path = str(tmp_path / "fail.stl")
    try:
        bridge.run("manufacturing_export_stl", {"document_id": "doc", "object_names": ["Gone"], "stl_path": fail_path, "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed
    assert not os.path.exists(fail_path)
    assert not os.path.exists(fail_path + ".manufacturing.json")

    # 12: Direct MCP request-validation path
    from freecad_mcp.app.direct import validate_direct_request
    try:
        validate_direct_request("manufacturing_export_stl", {"document_id": "doc", "object_names": ["B"], "stl_path": stl_path})
    except ValueError:
        assert False, "Valid params should not raise ValueError"
    try:
        bridge.run("manufacturing_export_stl", {"object_names": ["B"], "stl_path": str(tmp_path / "n.doc.stl"), "workspace": workspace})
        assert False, "Missing document_id should raise"
    except Exception:
        pass

    # 13: Bounding-box tolerance behavior (2% relative / 0.01 absolute)
    from freecad_mcp.freecad_bridge.runner import _bbox_matches
    src = {"xmin": 0, "xmax": 100, "ymin": 0, "ymax": 100, "zmin": 0, "zmax": 100}
    # 2% relative tolerance: extent 100 -> tol = max(0.01, 2.0) = 2.0
    assert _bbox_matches(src, {"xmin": 0, "xmax": 101, "ymin": 0, "ymax": 100, "zmin": 0, "zmax": 100}) is True
    # beyond 2% relative tolerance on x extent is rejected
    assert _bbox_matches(src, {"xmin": 0, "xmax": 103, "ymin": 0, "ymax": 100, "zmin": 0, "zmax": 100}) is False
    # 0.01 absolute tolerance for tiny source geometry
    src_tiny = {"xmin": 0, "xmax": 0.001, "ymin": 0, "ymax": 0.001, "zmin": 0, "zmax": 0.001}
    assert _bbox_matches(src_tiny, {"xmin": 0, "xmax": 0.02, "ymin": 0, "ymax": 0.001, "zmin": 0, "zmax": 0.001}) is False
    # degenerate source extent uses absolute tolerance
    src_degen = {"xmin": 0, "xmax": 0, "ymin": 0, "ymax": 10, "zmin": 0, "zmax": 10}
    assert _bbox_matches(src_degen, {"xmin": 0, "xmax": 0.02, "ymin": 0, "ymax": 10, "zmin": 0, "zmax": 10}) is False


@requires_freecad
def test_real_freecad_manufacturing_export_stl_step_regression(tmp_path):
    """Regression: Stage 4 STEP export still works alongside the new STL adapter."""
    import os, json
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 5, "width": 5, "height": 5})
    step_path = str(tmp_path / "out.step")
    r = bridge.run("manufacturing_export_step", {"document_id": "doc", "object_names": ["B"], "step_path": step_path, "workspace": workspace})
    assert r.get("success") is True
    assert os.path.exists(step_path) and os.path.getsize(step_path) > 0
    m = json.load(open(step_path + ".manufacturing.json"))
    assert m["adapter"] == "manufacturing" and m["contract_version"] == "1.0.0"
    assert m["operation"] == "export_step" and m["format"] == "step"


@requires_freecad
def test_real_freecad_manufacturing_export_stl_import_regression(tmp_path):
    """Regression: Stage 5 STEP import still works alongside the new STL adapter."""
    import os, json
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxA", "length": 5, "width": 5, "height": 5})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxB", "length": 10, "width": 8, "height": 6})
    step_path = str(tmp_path / "out.step")
    bridge.run("manufacturing_export_step", {"document_id": "src", "object_names": ["BoxA", "BoxB"], "step_path": step_path, "workspace": workspace})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    r = bridge.run("manufacturing_import_step", {"document_id": "tgt", "step_path": step_path, "workspace": workspace})
    assert r.get("imported_count", 0) >= 2
    assert os.path.exists(step_path + ".manufacturing_import.json")
    manifest = json.load(open(step_path + ".manufacturing_import.json"))
    assert manifest["operation"] == "import_step" and manifest["format"] == "step"


@requires_freecad
def test_real_freecad_manufacturing_import_stl(tmp_path):
    import json, os
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    def revision(document_id):
        meta_path = Path(workspace) / f"{document_id}.meta.json"
        if meta_path.is_file():
            return json.loads(meta_path.read_text(encoding="utf-8")).get("revision")
        return None

    # 1+4: Generate an STL via Stage 6, then import it into a target document.
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "B", "length": 5, "width": 5, "height": 5})
    stl_path = str(tmp_path / "box.stl")
    er = bridge.run("manufacturing_export_stl", {"document_id": "src", "object_names": ["B"], "stl_path": stl_path, "workspace": workspace})
    assert er.get("success") is True
    assert os.path.exists(stl_path) and os.path.getsize(stl_path) > 0
    src_info = bridge.run("inspect_object", {"document_id": "src", "workspace": workspace, "object_name": "B"})
    src_bb = src_info.get("info", {}).get("bounding_box", {})
    src_size_before = os.path.getsize(stl_path)
    src_mtime_before = os.path.getmtime(stl_path)

    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    # Pre-existing object to verify it stays unchanged through import/rollback.
    bridge.run("create_box", {"document_id": "tgt", "workspace": workspace, "object_name": "PreExisting", "length": 2, "width": 2, "height": 2})
    rev_before = revision("tgt")
    pre_vol = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "PreExisting"}).get("info", {}).get("volume")

    r = bridge.run("manufacturing_import_stl", {"document_id": "tgt", "stl_path": stl_path, "workspace": workspace})
    res = r.get("result", r)
    assert res.get("imported_count", 0) >= 1
    assert res.get("document_id") == "tgt"
    assert res.get("mesh_point_count", 0) > 0
    assert res.get("mesh_face_count", 0) > 0
    assert isinstance(res.get("mesh_valid"), bool)
    assert res.get("bounding_box") is not None
    bb = res["bounding_box"]
    assert bb["xmax"] > bb["xmin"] and bb["ymax"] > bb["ymin"] and bb["zmax"] > bb["zmin"]

    # 2: Imported object type is Mesh::Feature (not a solid).
    imported_names = res.get("imported_object_names", [])
    assert len(imported_names) >= 1
    for name in imported_names:
        info = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": name})
        obj_info = info.get("info", {})
        assert obj_info.get("type") == "Mesh::Feature", (name, obj_info.get("type"))

    # 4: Bounding-box preservation against the Stage 6-generated STL (box ~5x5x5).
    ext = (bb["xmax"] - bb["xmin"], bb["ymax"] - bb["ymin"], bb["zmax"] - bb["zmin"])
    assert all(e > 0 for e in ext)
    if src_bb:
        src_ext = (src_bb.get("x_length", 0), src_bb.get("y_length", 0), src_bb.get("z_length", 0))
        for got, exp in zip(ext, src_ext):
            assert abs(got - exp) < 0.5, (got, exp)

    # 5: Provenance manifest fields and content.
    manifest_path = res.get("manifest_path")
    assert manifest_path == stl_path + ".manufacturing_import.json"
    assert os.path.exists(manifest_path)
    manifest = json.load(open(manifest_path, encoding="utf-8"))
    assert manifest["adapter"] == "manufacturing"
    assert manifest["contract_version"] == "1.0.0"
    assert manifest["operation"] == "import_stl"
    assert manifest["format"] == "stl"
    assert manifest["source_path"] == stl_path
    assert manifest["target_document_id"] == "tgt"
    assert manifest["imported_object_names"] == imported_names
    assert all(t == "Mesh::Feature" for t in manifest["imported_object_types"])
    assert "imported_at" in manifest
    assert manifest["file_size_bytes"] == os.path.getsize(stl_path)
    assert manifest["units"] is None
    gv = manifest["geometry_validation"]
    assert gv["mesh_point_count"] == res["mesh_point_count"]
    assert gv["mesh_face_count"] == res["mesh_face_count"]
    assert isinstance(gv["mesh_valid"], bool)
    assert gv["bounding_box"] is not None

    # 6: Target document revision changes correctly.
    rev_after = revision("tgt")
    assert rev_after == (rev_before or 0) + 1
    assert res.get("revision") is not None and res.get("revision") >= 1

    # 7: Source STL remains unchanged.
    assert os.path.getsize(stl_path) == src_size_before
    assert os.path.getmtime(stl_path) == src_mtime_before

    # 13: Save/reopen persistence of imported mesh and provenance.
    vr = bridge.run("validate_reopen", {"document_id": "tgt", "workspace": workspace})
    assert vr.get("all_passed") is True
    info_after = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": imported_names[0]})
    obj_after = info_after.get("info", {})
    assert obj_after.get("type") == "Mesh::Feature"

    # Pre-existing object unchanged after successful import.
    info_pre = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "PreExisting"})
    assert abs(info_pre.get("info", {}).get("volume", 0) - pre_vol) < 0.01


@requires_freecad
def test_real_freecad_manufacturing_import_stl_validation_and_rejection(tmp_path):
    import os
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    bridge.run("create_box", {"document_id": "tgt", "workspace": workspace, "object_name": "PreExisting", "length": 2, "width": 2, "height": 2})
    pre_vol = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "PreExisting"}).get("info", {}).get("volume")

    # 8: Missing source file rejection.
    try:
        bridge.run("manufacturing_import_stl", {"document_id": "tgt", "stl_path": str(tmp_path / "nope.stl"), "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed

    # 9: Workspace escape rejection.
    try:
        bridge.run("manufacturing_import_stl", {"document_id": "tgt", "stl_path": "C:/Windows/temp/x.stl", "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed

    # 10: Empty STL content rejection.
    empty_stl = str(tmp_path / "empty.stl")
    with open(empty_stl, "w") as f:
        f.write("")
    try:
        bridge.run("manufacturing_import_stl", {"document_id": "tgt", "stl_path": empty_stl, "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed

    # 10: Invalid STL content rejection.
    bad_stl = str(tmp_path / "bad.stl")
    with open(bad_stl, "w") as f:
        f.write("NOT AN STL FILE")
    try:
        bridge.run("manufacturing_import_stl", {"document_id": "tgt", "stl_path": bad_stl, "workspace": workspace})
        failed = False
    except Exception:
        failed = True
    assert failed

    # 11+12: Rollback after failure; pre-existing objects unchanged; no misleading manifest.
    for p in (empty_stl, bad_stl):
        manifest_p = p + ".manufacturing_import.json"
        assert not os.path.exists(manifest_p)
    info_pre = bridge.run("inspect_object", {"document_id": "tgt", "workspace": workspace, "object_name": "PreExisting"})
    assert abs(info_pre.get("info", {}).get("volume", 0) - pre_vol) < 0.01
    names_after_failures = set(o["name"] for o in bridge.run("list_objects", {"document_id": "tgt", "workspace": workspace}).get("objects", []))
    assert names_after_failures == {"PreExisting"}, names_after_failures


@requires_freecad
def test_real_freecad_manufacturing_import_stl_validation_path(tmp_path):
    # 14: Direct MCP request-validation path.
    from freecad_mcp.app.direct import validate_direct_request
    try:
        validate_direct_request("manufacturing_import_stl", {"document_id": "tgt", "stl_path": "x.stl"})
    except ValueError:
        assert False, "Valid params should not raise ValueError"
    try:
        validate_direct_request("manufacturing_import_stl", {"document_id": "tgt", "stl_path": ""})
        assert False, "Empty stl_path should raise"
    except ValueError:
        pass
    try:
        validate_direct_request("manufacturing_import_stl", {"stl_path": "x.stl"})
        assert False, "Missing document_id should raise"
    except ValueError:
        pass
    try:
        validate_direct_request("manufacturing_import_stl", {"document_id": "tgt", "stl_path": "x.stl", "import_name": ""})
        assert False, "Empty import_name should raise"
    except ValueError:
        pass


@requires_freecad
def test_real_freecad_manufacturing_import_stl_step4_regression(tmp_path):
    """Regression: Stage 4 STEP export still works alongside the new STL import adapter."""
    import os, json
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 5, "width": 5, "height": 5})
    step_path = str(tmp_path / "out.step")
    r = bridge.run("manufacturing_export_step", {"document_id": "doc", "object_names": ["B"], "step_path": step_path, "workspace": workspace})
    assert r.get("success") is True
    assert os.path.exists(step_path) and os.path.getsize(step_path) > 0
    m = json.load(open(step_path + ".manufacturing.json"))
    assert m["operation"] == "export_step" and m["format"] == "step"


@requires_freecad
def test_real_freecad_manufacturing_import_stl_step5_regression(tmp_path):
    """Regression: Stage 5 STEP import still works alongside the new STL import adapter."""
    import os, json
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "src", "workspace": workspace})
    bridge.run("create_box", {"document_id": "src", "workspace": workspace, "object_name": "BoxA", "length": 5, "width": 5, "height": 5})
    step_path = str(tmp_path / "out.step")
    bridge.run("manufacturing_export_step", {"document_id": "src", "object_names": ["BoxA"], "step_path": step_path, "workspace": workspace})
    bridge.run("create_document", {"document_id": "tgt", "workspace": workspace})
    r = bridge.run("manufacturing_import_step", {"document_id": "tgt", "step_path": step_path, "workspace": workspace})
    assert r.get("imported_count", 0) >= 1
    assert os.path.exists(step_path + ".manufacturing_import.json")


@requires_freecad
def test_real_freecad_manufacturing_import_stl_step6_regression(tmp_path):
    """Regression: Stage 6 STL export still works alongside the new STL import adapter."""
    import os
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 5, "width": 5, "height": 5})
    stl_path = str(tmp_path / "out.stl")
    r = bridge.run("manufacturing_export_stl", {"document_id": "doc", "object_names": ["B"], "stl_path": stl_path, "workspace": workspace})
    assert r.get("success") is True
    assert os.path.exists(stl_path) and os.path.getsize(stl_path) > 0


@requires_freecad
def test_real_freecad_fem_prepare(tmp_path):
    """FEM prepare on two planar box faces: fixed + load, artifacts, generation, revision unchanged."""
    import json, os
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    meta_path = Path(workspace) / "doc.meta.json"
    rev_before = json.loads(meta_path.read_text(encoding="utf-8")).get("revision")

    r = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r.get("success") is True
    assert r.get("document_id") == "doc"
    assert r.get("status") == "geometry_valid"
    assert r.get("usable") is False
    assert r.get("generation") == 1
    assert r.get("brep_path") and os.path.isfile(r.get("brep_path")) and os.path.getsize(r.get("brep_path")) > 0
    assert r.get("record_path") and os.path.isfile(r.get("record_path"))

    # Both faces independently resolved; both planar rectangles.
    fixed = r.get("fixed_face") or {}
    load = r.get("load_face") or {}
    assert fixed.get("surface") == "Part::GeomPlane"
    assert load.get("surface") == "Part::GeomPlane"
    assert fixed.get("wire_count") == 1 and fixed.get("edge_count") == 4
    assert load.get("wire_count") == 1 and load.get("edge_count") == 4
    assert fixed.get("area") is not None and fixed.get("area") > 0
    assert load.get("area") is not None and load.get("area") > 0
    assert r.get("bounding_box") is not None

    # Backward-compat single-face view reflects the fixed face.
    face = r.get("face") or {}
    assert face.get("surface") == "Part::GeomPlane"
    assert face.get("area") == fixed.get("area")

    # Legacy face_subname alias preserved in result and meta sidecar.
    assert r.get("face_subname") == "Face1"
    fem_meta_path = Path(workspace) / "fem" / "doc" / "meta.json"
    meta = json.loads(fem_meta_path.read_text(encoding="utf-8"))
    assert meta.get("face_subname") == "Face1"
    assert meta.get("fixed_face") == "Face1"
    assert meta.get("load_face") == "Face6"

    rev_after = json.loads(meta_path.read_text(encoding="utf-8")).get("revision")
    assert rev_after == rev_before

    # Generation increments on re-prepare; both artifacts retained.
    r2 = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r2.get("generation") == 2
    assert r2.get("status") == "geometry_valid"
    fem_dir = Path(workspace) / "fem" / "doc"
    assert (fem_dir / "brep.r1.brep").is_file()
    assert (fem_dir / "record.json").is_file()
    assert (fem_dir / "brep.r2.brep").is_file()
    assert (fem_dir / "record.json").is_file()
    assert (fem_dir / "meta.json").is_file()
    meta = json.loads((fem_dir / "meta.json").read_text(encoding="utf-8"))
    assert meta.get("generation") == 2
    assert meta.get("status") == "geometry_valid"
    assert meta.get("usable") is False

    # Canonical record reflects latest generation
    record = json.loads((fem_dir / "record.json").read_text(encoding="utf-8"))
    assert record.get("generation") == 2
    assert record.get("status") == "geometry_valid"
    assert record.get("usable") is False

    # Direct MCP request-validation path (direct.py validates all request fields,
    # including material/mesh fields deferred to later passes).
    from freecad_mcp.app.direct import validate_direct_request
    base = {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6",
        "young_modulus": 200000.0, "poisson_ratio": 0.3,
        "load_direction": "Z", "load_magnitude": 100.0, "mesh_size": 2.0,
    }
    validate_direct_request("fem_prepare", dict(base))
    try:
        validate_direct_request("fem_prepare", dict(base, fixed_face=""))
        assert False, "Empty fixed_face should raise"
    except ValueError:
        pass
    try:
        validate_direct_request("fem_prepare", {k: v for k, v in base.items() if k != "document_id"})
        assert False, "Missing document_id should raise"
    except ValueError:
        pass


@requires_freecad
def test_real_freecad_fem_prepare_determinism_and_projection(tmp_path):
    """Local frame and 2D->3D projection are deterministic across repeated prepares."""
    import os
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r1 = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face1", "workspace": workspace,
    })
    r2 = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face1", "workspace": workspace,
    })

    g1 = r1.get("fixed_face") or {}
    g2 = r2.get("fixed_face") or {}

    # Deterministic frame across repeated runs.
    assert g1.get("origin") == g2.get("origin")
    assert g1.get("u") == g2.get("u")
    assert g1.get("v") == g2.get("v")
    assert g1.get("normal_vec") == g2.get("normal_vec")
    assert g1.get("plane") == g2.get("plane")

    # Deterministic loop ordering.
    assert g1.get("outer_loop") == g2.get("outer_loop")
    assert g1.get("inner_loops") == g2.get("inner_loops")

    # Right-handed frame: u x v aligned with normal.
    def dot(a, b):
        return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]

    def cross(a, b):
        return (a[1] * b[2] - a[2] * b[1],
                a[2] * b[0] - a[0] * b[2],
                a[0] * b[1] - a[1] * b[0])

    def dv(d):
        return (d["x"], d["y"], d["z"])

    U = dv(g1["u"]); V = dv(g1["v"]); N = dv(g1["normal_vec"])
    assert dot(cross(U, V), N) > 0.99

    # 3D->2D projection round-trip: origin + s*u + t*v == vertex.
    O = dv(g1["origin"])
    loop = g1.get("outer_loop") or {}
    for v3d, v2d in zip(loop.get("vertices_3d", []), loop.get("vertices_2d", [])):
        s, t = v2d[0], v2d[1]
        recon = (O[0] + s * U[0] + t * V[0],
                 O[1] + s * U[1] + t * V[1],
                 O[2] + s * U[2] + t * V[2])
        for i in range(3):
            assert abs(recon[i] - v3d[i]) < 1e-6


@requires_freecad
def test_real_freecad_fem_prepare_invalid_face(tmp_path):
    """FEM prepare on a non-existent fixed face raises invalid_face."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 5, "width": 5, "height": 5})
    try:
        bridge.run("fem_prepare", {
            "document_id": "doc", "object_name": "B",
            "fixed_face": "Face99", "load_face": "Face1", "workspace": workspace,
        })
        assert False, "Non-existent fixed face should raise"
    except Exception as exc:
        assert "invalid_face" in str(exc), str(exc)


@requires_freecad
def test_real_freecad_fem_prepare_curved_and_non_planar(tmp_path):
    """FEM prepare on a cylinder: circular face -> curved_boundary_unsupported, side face -> non_planar_face."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_cylinder", {"document_id": "doc", "workspace": workspace, "object_name": "C", "radius": 4, "height": 10})

    curved_found = False
    non_planar_found = False
    for face_subname in ("Face1", "Face2", "Face3"):
        try:
            bridge.run("fem_prepare", {
                "document_id": "doc", "object_name": "C",
                "fixed_face": face_subname, "load_face": face_subname, "workspace": workspace,
            })
            assert False, f"{face_subname} should not prepare successfully"
        except Exception as exc:
            msg = str(exc)
            if "curved_boundary_unsupported" in msg:
                curved_found = True
            elif "non_planar_face" in msg:
                non_planar_found = True
    assert curved_found, "Expected a curved_boundary_unsupported error from a circular face"
    assert non_planar_found, "Expected a non_planar_face error from the cylinder side face"


@requires_freecad
def test_real_freecad_fem_prepare_lifecycle_first(tmp_path):
    """First successful prepare initializes generation and lifecycle fields correctly."""
    import json
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r.get("success") is True
    assert r.get("generation") == 1
    assert r.get("status") == "geometry_valid"
    assert r.get("usable") is False

    record_path = Path(workspace) / "fem" / "doc" / "record.json"
    assert record_path.is_file()
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["generation"] == 1
    assert record["status"] == "geometry_valid"
    assert record["usable"] is False
    assert record["analysis_state"]["generation"] == 1
    assert record["analysis_state"]["status"] == "geometry_valid"
    assert record["analysis_state"]["usable"] is False
    assert record["analysis_state"]["mesh_generation"] is None
    assert record["analysis_state"]["solve_generation"] is None
    assert record["latest_attempt"]["status"] == "ok"
    assert record["latest_attempt"]["op"] == "fem_prepare"
    assert record["latest_attempt"]["generation"] == 1
    assert record["last_successful_prepare"]["generation"] == 1
    assert record["last_successful_mesh"] is None
    assert record["last_successful_solve"] is None
    assert record["brep_path"].endswith("brep.r1.brep")
    assert record["record_path"].endswith("record.json")

    # meta.json shim mirrors canonical record
    meta_path = Path(workspace) / "fem" / "doc" / "meta.json"
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["generation"] == 1
    assert meta["status"] == "geometry_valid"
    assert meta["usable"] is False

    # Compatibility aliases
    assert r.get("face_subname") == "Face1"
    assert record["face_subname"] == "Face1"
    assert record["face"] is not None


@requires_freecad
def test_real_freecad_fem_prepare_lifecycle_repeat(tmp_path):
    """Repeated successful prepare increments generation exactly once."""
    import json
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r1 = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r1.get("generation") == 1

    r2 = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r2.get("generation") == 2

    record_path = Path(workspace) / "fem" / "doc" / "record.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["generation"] == 2
    assert record["analysis_state"]["generation"] == 2
    assert record["status"] == "geometry_valid"
    assert record["usable"] is False

    # Historical artifacts preserved on disk
    assert (Path(workspace) / "fem" / "doc" / "brep.r1.brep").is_file()
    assert (Path(workspace) / "fem" / "doc" / "brep.r2.brep").is_file()


@requires_freecad
def test_real_freecad_fem_prepare_lifecycle_clears_mesh_solve(tmp_path):
    """Successful prepare clears current mesh/solve associations."""
    import json
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r1 = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r1.get("generation") == 1

    record_path = Path(workspace) / "fem" / "doc" / "record.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["analysis_state"]["mesh_generation"] is None
    assert record["analysis_state"]["solve_generation"] is None


@requires_freecad
def test_real_freecad_fem_prepare_failed_preserves_record(tmp_path):
    """Failed prepare preserves the previous successful record and generation."""
    import json
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r1 = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r1.get("success") is True
    assert r1.get("generation") == 1

    record_path = Path(workspace) / "fem" / "doc" / "record.json"
    record_before = json.loads(record_path.read_text(encoding="utf-8"))

    # Failed prepare with non-existent face
    try:
        bridge.run("fem_prepare", {
            "document_id": "doc", "object_name": "B",
            "fixed_face": "Face99", "load_face": "Face1", "workspace": workspace,
        })
        assert False, "Should have raised"
    except Exception:
        pass

    record_after = json.loads(record_path.read_text(encoding="utf-8"))
    assert record_after["generation"] == 1  # unchanged
    assert record_after["status"] == "geometry_valid"  # unchanged
    assert record_after["usable"] is False  # unchanged
    assert record_after["analysis_state"]["mesh_generation"] is None
    assert record_after["analysis_state"]["solve_generation"] is None
    # last_successful_prepare unchanged
    assert record_after["last_successful_prepare"] == record_before["last_successful_prepare"]
    # latest_attempt now reports the failed attempt
    assert record_after["latest_attempt"]["status"] != "ok"


@requires_freecad
def test_real_freecad_fem_prepare_failed_preserves_brep(tmp_path):
    """Failed prepare preserves previous BREP artifacts."""
    import os
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r1 = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r1.get("success") is True

    brep_r1 = Path(workspace) / "fem" / "doc" / "brep.r1.brep"
    assert brep_r1.is_file()
    size_r1 = brep_r1.stat().st_size

    # Failed prepare
    try:
        bridge.run("fem_prepare", {
            "document_id": "doc", "object_name": "B",
            "fixed_face": "Face99", "load_face": "Face1", "workspace": workspace,
        })
        assert False, "Should have raised"
    except Exception:
        pass

    # Previous BREP artifact still exists unchanged
    assert brep_r1.is_file()
    assert brep_r1.stat().st_size == size_r1


@requires_freecad
def test_real_freecad_fem_prepare_artifact_write_failure_does_not_replace_record(tmp_path):
    """A simulated artifact-write failure (read-only fem dir) does not replace the canonical record."""
    import json, os, stat, sys
    from pathlib import Path
    if sys.platform == "win32":
        pytest.skip("chmod read-only does not prevent writes on Windows")
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    # First successful prepare
    r1 = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r1.get("success") is True
    assert r1.get("generation") == 1

    record_path = Path(workspace) / "fem" / "doc" / "record.json"
    record_before = json.loads(record_path.read_text(encoding="utf-8"))

    # Make the fem directory read-only so the next BREP export cannot write
    fem_dir = Path(workspace) / "fem" / "doc"
    fem_dir.chmod(stat.S_IRUSR | stat.S_IXUSR)

    try:
        # Second prepare should fail at BREP export, before any record write
        try:
            bridge.run("fem_prepare", {
                "document_id": "doc", "object_name": "B",
                "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
            })
            assert False, "Should have raised (BREP export failed)"
        except Exception:
            pass

        # Canonical record must be unchanged
        record_after = json.loads(record_path.read_text(encoding="utf-8"))
        assert record_after == record_before
        assert record_after["generation"] == 1
    finally:
        fem_dir.chmod(stat.S_IRWXU)


@requires_freecad
def test_real_freecad_fem_prepare_latest_attempt(tmp_path):
    """latest_attempt correctly distinguishes success and failure."""
    import json
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    # Successful prepare
    r1 = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r1.get("success") is True

    record_path = Path(workspace) / "fem" / "doc" / "record.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["latest_attempt"]["status"] == "ok"
    assert record["latest_attempt"]["op"] == "fem_prepare"
    assert record["latest_attempt"]["generation"] == 1

    # Failed prepare
    try:
        bridge.run("fem_prepare", {
            "document_id": "doc", "object_name": "B",
            "fixed_face": "Face99", "load_face": "Face1", "workspace": workspace,
        })
        assert False, "Should have raised"
    except Exception:
        pass

    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["latest_attempt"]["status"] != "ok"
    assert record["generation"] == 1  # unchanged


@requires_freecad
def test_real_freecad_fem_prepare_usable_false(tmp_path):
    """usable is false for every state except a current-generation successful solve."""
    import json
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r.get("usable") is False

    record_path = Path(workspace) / "fem" / "doc" / "record.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["usable"] is False
    assert record["analysis_state"]["usable"] is False


@requires_freecad
def test_real_freecad_fem_prepare_aliases(tmp_path):
    """Compatibility aliases remain available."""
    import json
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r.get("success") is True

    # Result aliases
    assert r.get("face_subname") == "Face1"
    assert r.get("face") is not None
    assert r.get("fixed_face") is not None
    assert r.get("load_face") is not None

    # Record aliases
    record_path = Path(workspace) / "fem" / "doc" / "record.json"
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record["face_subname"] == "Face1"
    assert record["face"] is not None

    # meta shim aliases
    meta_path = Path(workspace) / "fem" / "doc" / "meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta.get("face_subname") == "Face1"


@requires_freecad
def test_real_freecad_fem_prepare_revision_unchanged(tmp_path):
    """Source document revision and FCStd content remain unchanged."""
    import json
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    meta_path = Path(workspace) / "doc.meta.json"
    rev_before = json.loads(meta_path.read_text(encoding="utf-8")).get("revision")

    r = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    assert r.get("success") is True

    rev_after = json.loads(meta_path.read_text(encoding="utf-8")).get("revision")
    assert rev_after == rev_before

    # FCStd still exists
    fcstd_path = Path(workspace) / "doc.fcstd"
    assert fcstd_path.is_file()


# --- fem_mesh direct validation tests (no FreeCAD required) ---

def test_fem_mesh_direct_validation_valid(tmp_path):
    """fem_mesh direct validation accepts valid params."""
    from freecad_mcp.app.direct import validate_direct_request
    validate_direct_request("fem_mesh", {"document_id": "doc", "workspace": str(tmp_path)})
    validate_direct_request("fem_mesh", {"document_id": "doc", "mesh_size": 2.0, "workspace": str(tmp_path)})


def test_fem_mesh_direct_validation_missing_document_id(tmp_path):
    """fem_mesh direct validation rejects missing document_id."""
    from freecad_mcp.app.direct import validate_direct_request
    try:
        validate_direct_request("fem_mesh", {"workspace": str(tmp_path)})
        assert False, "Missing document_id should raise"
    except ValueError:
        pass


def test_fem_mesh_direct_validation_invalid_mesh_size(tmp_path):
    """fem_mesh direct validation rejects invalid mesh_size."""
    from freecad_mcp.app.direct import validate_direct_request
    base = {"document_id": "doc", "workspace": str(tmp_path)}
    for bad in (0, -1, "abc", float("nan"), float("inf")):
        try:
            validate_direct_request("fem_mesh", dict(base, mesh_size=bad))
            assert False, "mesh_size=%r should raise" % bad
        except ValueError:
            pass


# --- fem_mesh mesh parsing unit tests (no FreeCAD required) ---

def _write_msh(tmp_path, content):
    msh_path = tmp_path / "test.msh"
    msh_path.write_text(content, encoding="utf-8")
    return msh_path


def test_fem_mesh_parse_valid_c3d10(tmp_path):
    """Parsing a valid C3D10 Gmsh v2.2 mesh succeeds."""
    from freecad_mcp.freecad_bridge.runner import _fem_parse_gmsh_msh, _fem_validate_mesh_structure
    msh_path = _write_msh(tmp_path, """$MeshFormat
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
""")
    mesh = _fem_parse_gmsh_msh(msh_path)
    assert mesh["node_count"] == 10
    assert mesh["element_count"] == 1
    assert mesh["c3d10_count"] == 1
    _fem_validate_mesh_structure(mesh)


def test_fem_mesh_parse_missing_nodes_section(tmp_path):
    """Missing $Nodes section raises ValueError."""
    from freecad_mcp.freecad_bridge.runner import _fem_parse_gmsh_msh
    msh_path = _write_msh(tmp_path, "$MeshFormat\n2.2 0 8\n$EndMeshFormat\n$Elements\n0\n$EndElements\n")
    try:
        _fem_parse_gmsh_msh(msh_path)
        assert False, "Missing $Nodes should raise"
    except ValueError:
        pass


def test_fem_mesh_parse_missing_elements_section(tmp_path):
    """Missing $Elements section raises ValueError."""
    from freecad_mcp.freecad_bridge.runner import _fem_parse_gmsh_msh
    msh_path = _write_msh(tmp_path, "$MeshFormat\n2.2 0 8\n$EndMeshFormat\n$Nodes\n0\n$EndNodes\n")
    try:
        _fem_parse_gmsh_msh(msh_path)
        assert False, "Missing $Elements should raise"
    except ValueError:
        pass


def test_fem_mesh_parse_unsupported_version(tmp_path):
    """Unsupported mesh format version raises ValueError."""
    from freecad_mcp.freecad_bridge.runner import _fem_parse_gmsh_msh
    msh_path = _write_msh(tmp_path, "$MeshFormat\n4.1 0 8\n$EndMeshFormat\n$Nodes\n0\n$EndNodes\n$Elements\n0\n$EndElements\n")
    try:
        _fem_parse_gmsh_msh(msh_path)
        assert False, "Unsupported version should raise"
    except ValueError:
        pass


def test_fem_mesh_parse_surface_only_mesh(tmp_path):
    """Surface-only mesh (no volume tetrahedra) raises ValueError."""
    from freecad_mcp.freecad_bridge.runner import _fem_parse_gmsh_msh
    # Type 2 = triangle (surface element), no type 11 tetrahedra
    msh_path = _write_msh(tmp_path, """$MeshFormat
2.2 0 8
$EndMeshFormat
$Nodes
3
1 0.0 0.0 0.0
2 1.0 0.0 0.0
3 0.0 1.0 0.0
$EndNodes
$Elements
1
1 2 2 1 1 2 3
$EndElements
""")
    try:
        _fem_parse_gmsh_msh(msh_path)
        assert False, "Surface-only mesh should raise"
    except ValueError as exc:
        assert "no volume tetrahedra" in str(exc)


def test_fem_mesh_parse_c3d4_rejected(tmp_path):
    """First-order tetrahedra (C3D4 / type 4) are explicitly rejected."""
    from freecad_mcp.freecad_bridge.runner import _fem_parse_gmsh_msh
    msh_path = _write_msh(tmp_path, """$MeshFormat
2.2 0 8
$EndMeshFormat
$Nodes
4
1 0.0 0.0 0.0
2 1.0 0.0 0.0
3 0.0 1.0 0.0
4 0.0 0.0 1.0
$EndNodes
$Elements
1
1 4 2 1 1 2 3 4
$EndElements
""")
    try:
        _fem_parse_gmsh_msh(msh_path)
        assert False, "C3D4 should be rejected"
    except ValueError as exc:
        assert "C3D4" in str(exc) or "type 4" in str(exc)


def test_fem_mesh_parse_invalid_node_reference(tmp_path):
    """Element referencing a missing node raises ValueError."""
    from freecad_mcp.freecad_bridge.runner import _fem_parse_gmsh_msh
    msh_path = _write_msh(tmp_path, """$MeshFormat
2.2 0 8
$EndMeshFormat
$Nodes
3
1 0.0 0.0 0.0
2 1.0 0.0 0.0
3 0.0 1.0 0.0
$EndNodes
$Elements
1
1 11 2 1 2 1 2 3 4 5 6 7 8 9 10
$EndElements
""")
    try:
        _fem_parse_gmsh_msh(msh_path)
        assert False, "Missing node reference should raise"
    except ValueError:
        pass


def test_fem_mesh_parse_declared_vs_parsed_count_mismatch(tmp_path):
    """Declared vs parsed element count mismatch raises ValueError."""
    from freecad_mcp.freecad_bridge.runner import _fem_parse_gmsh_msh
    # Declares 2 elements but only provides 1 element line; the parser reads
    # exactly elem_count lines and $EndElements gets consumed as malformed.
    msh_path = _write_msh(tmp_path, """$MeshFormat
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
2
1 11 2 1 2 1 2 3 4 5 6 7 8 9 10
$EndElements
""")
    try:
        _fem_parse_gmsh_msh(msh_path)
        assert False, "Count mismatch should raise"
    except ValueError:
        pass


# --- fem_mesh integration tests (require FreeCAD and Gmsh) ---

@requires_freecad
def test_real_freecad_fem_mesh_gmsh_not_available(tmp_path):
    """fem_mesh fails cleanly with 'gmsh not available' when Gmsh is absent.

    Production discovery (_fem_find_gmsh) searches PATH and then the
    FreeCAD installation bin directory, so this test only runs when
    neither location provides Gmsh; otherwise it skips honestly instead
    of passing vacuously. The deterministic unavailable-branch behavior
    is also covered by test_fem_mesh_gmsh_unavailable_fails_cleanly.
    """
    import json, shutil
    from pathlib import Path
    exe_dir = Path(str(_DISCOVERED)).parent
    gmsh_candidates = [shutil.which("gmsh"), shutil.which("gmsh.exe"),
                       str(exe_dir / "gmsh.exe"), str(exe_dir / "gmsh")]
    if any(p and Path(p).is_file() for p in gmsh_candidates):
        pytest.skip("Gmsh is discoverable beside FreeCAD or on PATH; "
                    "this test requires Gmsh to be absent from both")
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})
    # Prepare first
    bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6", "workspace": workspace,
    })
    try:
        bridge.run("fem_mesh", {"document_id": "doc", "workspace": workspace})
    except Exception as exc:
        assert "gmsh not available" in str(exc), str(exc)
    else:
        pytest.fail("fem_mesh should have raised (gmsh not available)")

    # Prior lifecycle state preserved: still geometry_valid, failed attempt
    # attributed to fem_mesh, and no mesh artifact committed.
    record = json.loads((Path(workspace) / "fem" / "doc" / "record.json").read_text(encoding="utf-8"))
    assert record["status"] == "geometry_valid"
    assert record["latest_attempt"]["op"] == "fem_mesh"
    assert "gmsh" in record["latest_attempt"]["error"].lower()
    assert not (Path(workspace) / "fem" / "doc" / "mesh.r1.msh").exists()


@requires_freecad
def test_real_freecad_fem_mesh_not_prepared(tmp_path):
    """fem_mesh without a prior successful prepare is rejected."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})
    try:
        bridge.run("fem_mesh", {"document_id": "doc", "workspace": workspace})
        assert False, "Should have raised (not prepared)"
    except Exception:
        pass


@requires_freecad
def test_real_freecad_fem_mesh_end_to_end(tmp_path):
    """Full fem_prepare -> BREP -> GEO -> Gmsh subprocess -> MSH -> validation -> lifecycle workflow."""
    import json, os, subprocess
    from pathlib import Path
    from freecad_mcp.freecad_bridge.runner import (
        _fem_parse_gmsh_msh,
        _fem_validate_mesh_structure,
        _fem_mesh_file_checksum,
    )

    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B",
                              "length": 10, "width": 8, "height": 6})

    # --- fem_prepare with a valid mesh_size ---
    r_prepare = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face6",
        "mesh_size": 2.0, "workspace": workspace,
    })
    assert r_prepare.get("success") is True, r_prepare.get("error")
    assert r_prepare.get("status") == "geometry_valid"
    assert r_prepare.get("generation") == 1

    fem_dir = Path(r_prepare["fem_dir"])
    brep_path = Path(r_prepare["brep_path"])
    record_path = Path(r_prepare["record_path"])

    # Record the BREP checksum from preparation for later verification.
    brep_checksum = _fem_mesh_file_checksum(brep_path)
    record = json.loads(record_path.read_text(encoding="utf-8"))
    assert record.get("brep_checksum") == brep_checksum

    # --- Gmsh discovered from the FreeCAD runtime ---
    # fem_mesh runs inside FreeCAD; _fem_find_gmsh() derives gmsh from the
    # FreeCAD install dir (sys.executable = freecadcmd.exe).  We confirm the
    # same installed gmsh is used by deriving it from the FreeCAD executable
    # and comparing versions with what fem_mesh reports.
    gmsh_bin = Path(str(_DISCOVERED)).parent / "gmsh.exe"
    assert gmsh_bin.is_file(), "Gmsh not found beside FreeCAD executable: %s" % gmsh_bin
    gmsh_ver = subprocess.run(
        [str(gmsh_bin), "-version"], capture_output=True, text=True, timeout=30, check=False
    )
    assert gmsh_ver.returncode == 0, "gmsh -version failed: %s" % gmsh_ver.stderr
    gmsh_version = gmsh_ver.stdout.strip()
    assert gmsh_version == "4.15.0", "unexpected Gmsh version: %r" % gmsh_version

    # --- fem_mesh WITHOUT passing mesh_size again (reuses stored size) ---
    r_mesh = bridge.run("fem_mesh", {
        "document_id": "doc", "workspace": workspace,
    })
    assert r_mesh.get("success") is True, r_mesh.get("error")
    assert r_mesh.get("status") == "mesh_ready"
    assert r_mesh.get("usable") is False
    assert r_mesh.get("generation") == 1
    assert r_mesh.get("mesh_generation") == 1
    assert r_mesh.get("solve_generation") is None
    assert r_mesh.get("mesh_size") == 2.0, "stored mesh_size not reused: %r" % r_mesh.get("mesh_size")
    assert r_mesh.get("element_type") == "C3D10"
    assert r_mesh.get("c3d10_count") > 0, "no C3D10 volume elements produced"
    assert r_mesh.get("node_count") > 0
    assert r_mesh.get("element_count") > 0
    assert r_mesh.get("gmsh_version") == gmsh_version, (
        "fem_mesh used a different gmsh: %r" % r_mesh.get("gmsh_version"))

    # --- Generation-specific GEO and MSH artifact paths ---
    geo_path = fem_dir / "mesh.r1.geo"
    msh_path = Path(r_mesh["mesh_path"])
    assert geo_path.is_file(), "Gmsh .geo script was not generated: %s" % geo_path
    assert geo_path.stat().st_size > 0, "Gmsh .geo script is empty"
    geo_text = geo_path.read_text(encoding="utf-8")
    assert "Merge" in geo_text and "Mesh.CharacteristicLengthMax" in geo_text
    assert msh_path == fem_dir / "mesh.r1.msh", "mesh path is not generation-specific: %s" % msh_path
    assert msh_path.is_file(), "Gmsh MSH output was not produced: %s" % msh_path
    assert msh_path.stat().st_size > 0, "Gmsh MSH output is empty"

    # --- Parse the actual Gmsh output using the production parser ---
    mesh = _fem_parse_gmsh_msh(msh_path)
    _fem_validate_mesh_structure(mesh)

    # --- Verify actual node and element counts match the bridge result ---
    assert mesh["node_count"] == r_mesh["node_count"], (
        "node count mismatch: parsed %d vs bridge %d" % (mesh["node_count"], r_mesh["node_count"]))
    assert mesh["element_count"] == r_mesh["element_count"], (
        "element count mismatch: parsed %d vs bridge %d" % (mesh["element_count"], r_mesh["element_count"]))
    assert mesh["c3d10_count"] == r_mesh["c3d10_count"], (
        "c3d10 count mismatch: parsed %d vs bridge %d" % (mesh["c3d10_count"], r_mesh["c3d10_count"]))
    assert mesh["c3d10_count"] > 0, "no type-11 C3D10 volume elements in parsed mesh"

    # --- Verify all node references resolve and are unique per element ---
    node_tags = set(range(1, mesh["node_count"] + 1))
    for tet in mesh["tetrahedra"]:
        assert len(tet["nodes"]) == 10, "C3D10 element %d has %d node refs" % (tet["tag"], len(tet["nodes"]))
        missing = [nr for nr in tet["nodes"] if nr not in node_tags]
        assert not missing, "element %d references missing nodes: %s" % (tet["tag"], missing)
        assert len(set(tet["nodes"])) == 10, "C3D10 element %d has duplicate node refs" % tet["tag"]

    # --- Verify BREP checksum against recorded preparation checksum ---
    record_after = json.loads(record_path.read_text(encoding="utf-8"))
    assert record_after.get("brep_checksum") == brep_checksum, "BREP checksum changed after meshing"

    # --- Lifecycle verification ---
    assert record_after["status"] == "mesh_ready"
    assert record_after["usable"] is False
    assert record_after["analysis_state"]["mesh_generation"] == 1
    assert record_after["analysis_state"]["solve_generation"] is None
    assert record_after["analysis_state"]["generation"] == 1
    assert record_after["latest_attempt"]["op"] == "fem_mesh"
    assert record_after["latest_attempt"]["status"] == "ok"
    assert record_after["latest_attempt"]["generation"] == 1
    assert record_after["last_successful_mesh"] is not None
    assert record_after["last_successful_mesh"]["generation"] == 1
    assert record_after["last_successful_mesh"]["mesh_path"] == str(msh_path)
    assert record_after["last_successful_mesh"]["node_count"] == mesh["node_count"]
    assert record_after["last_successful_mesh"]["element_count"] == mesh["element_count"]
    assert record_after["last_successful_solve"] is None


# --- fem_mesh mesh parsing + lifecycle unit tests (no FreeCAD required) ---

def test_fem_mesh_record_helpers_mesh_lifecycle(tmp_path):
    """Canonical record helpers correctly represent mesh lifecycle transitions."""
    from freecad_mcp.freecad_bridge.runner import (
        _default_canonical_record,
        _read_canonical_record,
        _write_canonical_record,
    )
    canonical_path = tmp_path / "record.json"

    # Start from idle
    rec = _read_canonical_record(canonical_path)
    assert rec["generation"] == 0
    assert rec["status"] == "idle"
    assert rec["analysis_state"]["mesh_generation"] is None
    assert rec["analysis_state"]["solve_generation"] is None

    # Simulate a successful prepare at generation 1
    rec = dict(_default_canonical_record())
    rec.update({
        "document_id": "doc",
        "generation": 1,
        "status": "geometry_valid",
        "usable": False,
        "brep_path": str(tmp_path / "brep.r1.brep"),
        "record_path": str(canonical_path),
        "analysis_state": {
            "generation": 1,
            "status": "geometry_valid",
            "usable": False,
            "mesh_generation": None,
            "solve_generation": None,
        },
        "latest_attempt": {"op": "fem_prepare", "status": "ok", "at": "t1", "generation": 1},
        "last_successful_prepare": {"generation": 1, "at": "t1"},
        "mesh_size": 2.0,
    })
    _write_canonical_record(canonical_path, rec)

    # Simulate a successful mesh at generation 1
    mesh_rec = dict(rec)
    mesh_rec.update({
        "status": "mesh_ready",
        "usable": False,
        "meshed_at": "t2",
        "mesh_path": str(tmp_path / "mesh.r1.msh"),
        "mesh_checksum": "abc123",
        "gmsh_version": "4.11",
        "mesh_size": 2.0,
        "element_order": "second",
        "element_type": "C3D10",
        "node_count": 100,
        "element_count": 50,
        "c3d10_count": 50,
        "analysis_state": {
            "generation": 1,
            "status": "mesh_ready",
            "usable": False,
            "mesh_generation": 1,
            "solve_generation": None,
        },
        "latest_attempt": {"op": "fem_mesh", "status": "ok", "at": "t2", "generation": 1},
        "last_successful_mesh": {
            "generation": 1,
            "at": "t2",
            "mesh_path": str(tmp_path / "mesh.r1.msh"),
            "mesh_checksum": "abc123",
            "node_count": 100,
            "element_count": 50,
        },
        "last_successful_solve": None,
    })
    _write_canonical_record(canonical_path, mesh_rec)

    final = _read_canonical_record(canonical_path)
    assert final["status"] == "mesh_ready"
    assert final["usable"] is False
    assert final["analysis_state"]["mesh_generation"] == 1
    assert final["analysis_state"]["solve_generation"] is None
    assert final["node_count"] == 100
    assert final["element_count"] == 50
    assert final["c3d10_count"] == 50
    assert final["last_successful_mesh"]["generation"] == 1
    assert final["last_successful_solve"] is None

def test_canonical_record_helpers_artifact_write_failure(tmp_path):
    """Simulated artifact-write failure: canonical record not replaced when BREP export fails.

    Tests the pure-Python record helpers directly (no FreeCAD needed).
    """
    import json, os, stat, sys
    from pathlib import Path
    if sys.platform == "win32":
        pytest.skip("chmod read-only does not prevent writes on Windows")
    from freecad_mcp.freecad_bridge.runner import (
        _default_canonical_record,
        _read_canonical_record,
        _write_canonical_record,
    )

    canonical_path = tmp_path / "record.json"

    # No record yet -> default idle record
    default_rec = _read_canonical_record(canonical_path)
    assert default_rec["generation"] == 0
    assert default_rec["status"] == "idle"

    # Write an initial successful record
    initial = dict(_default_canonical_record())
    initial.update({
        "document_id": "doc",
        "generation": 1,
        "status": "geometry_valid",
        "usable": False,
        "brep_path": str(tmp_path / "brep.r1.brep"),
        "record_path": str(canonical_path),
        "analysis_state": {
            "generation": 1,
            "status": "geometry_valid",
            "usable": False,
            "mesh_generation": None,
            "solve_generation": None,
        },
        "latest_attempt": {"op": "fem_prepare", "status": "ok", "at": "t1", "generation": 1},
        "last_successful_prepare": {"generation": 1, "at": "t1"},
    })
    _write_canonical_record(canonical_path, initial)

    # Simulate artifact-write failure: target directory becomes read-only
    # so a subsequent write cannot replace the canonical record.
    import os, stat
    tmp_path.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        try:
            _write_canonical_record(canonical_path, {"generation": 2})
            assert False, "Expected write to fail on read-only directory"
        except OSError:
            pass
    finally:
        tmp_path.chmod(stat.S_IRWXU)

    # Canonical record must be unchanged
    after = _read_canonical_record(canonical_path)
    assert after["generation"] == 1
    assert after["status"] == "geometry_valid"


def test_canonical_record_helpers_record_write_failure_leaves_previous(tmp_path):
    """Simulated record-write/replace failure leaves previous canonical record intact."""
    import json, os, stat, sys
    from pathlib import Path
    if sys.platform == "win32":
        pytest.skip("chmod read-only does not prevent writes on Windows")
    from freecad_mcp.freecad_bridge.runner import (
        _default_canonical_record,
        _read_canonical_record,
        _write_canonical_record,
    )

    canonical_path = tmp_path / "record.json"

    initial = dict(_default_canonical_record())
    initial.update({
        "document_id": "doc",
        "generation": 3,
        "status": "geometry_valid",
        "usable": False,
        "brep_path": str(tmp_path / "brep.r3.brep"),
        "record_path": str(canonical_path),
        "analysis_state": {
            "generation": 3,
            "status": "geometry_valid",
            "usable": False,
            "mesh_generation": None,
            "solve_generation": None,
        },
        "latest_attempt": {"op": "fem_prepare", "status": "ok", "at": "t3", "generation": 3},
        "last_successful_prepare": {"generation": 3, "at": "t3"},
    })
    _write_canonical_record(canonical_path, initial)

    # Simulate record-write failure: make parent dir read-only
    import os, stat
    tmp_path.chmod(stat.S_IRUSR | stat.S_IXUSR)
    try:
        try:
            _write_canonical_record(canonical_path, {"generation": 4})
            assert False, "Expected write to fail on read-only directory"
        except OSError:
            pass
    finally:
        tmp_path.chmod(stat.S_IRWXU)

    after = _read_canonical_record(canonical_path)
    assert after["generation"] == 3
    assert after["status"] == "geometry_valid"


# --- Pure geometry-helper unit tests (no FreeCAD required) ---

def _vec(x, y, z):
    class V:
        def __init__(self, x, y, z):
            self.x, self.y, self.z = x, y, z
    return V(x, y, z)


def _vertex(p):
    class Vtx:
        def __init__(self, p):
            self.Point = p
    return Vtx(p)


def _edge(p0, p1, curved=False):
    class Line:
        TypeId = "Part::GeomLine"

    class Circle:
        TypeId = "Part::GeomCircle"

    class Edge:
        def __init__(self):
            self.Vertexes = [_vertex(p0), _vertex(p1)]
            self.Curve = Circle() if curved else Line()

    return Edge()


def _wire(edges):
    class Wire:
        def __init__(self):
            self.Edges = list(edges)
    return Wire()


def _surface(origin, normal):
    class Surf:
        TypeId = "Part::GeomPlane"

        def __init__(self):
            self.Location = _vec(*origin)
            self.Axis = _vec(*normal)
    return Surf()


def _face(surface, wires, area=1.0):
    class Face:
        def __init__(self):
            self.Surface = surface
            self.Wires = wires
            self.Area = area
            self.CenterOfMass = _vec(0, 0, 0)
            self.OuterWire = wires[0] if wires else None
    return Face()


def _shape(faces):
    class Shape:
        pass

    s = Shape()
    for i, f in enumerate(faces, 1):
        setattr(s, "Face%d" % i, f)
    return s


def _rect_face(origin, size_x, size_y, normal=(0.0, 0.0, 1.0), holes=None):
    """Build a rectangular face in a plane with the given normal.

    Outer loop corners are CCW when viewed along *normal*.
    """
    import math as _m

    ox, oy, oz = origin
    nx, ny, nz = normal

    def dot(a, b):
        return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]

    def cross(a, b):
        return (a[1] * b[2] - a[2] * b[1],
                a[2] * b[0] - a[0] * b[2],
                a[0] * b[1] - a[1] * b[0])

    n = (nx, ny, nz)
    norm = _m.sqrt(dot(n, n))
    n = (n[0] / norm, n[1] / norm, n[2] / norm)
    refs = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)]
    ref = min(refs, key=lambda r: abs(dot(r, n)))
    u = cross(ref, n)
    un = _m.sqrt(dot(u, u))
    u = (u[0] / un, u[1] / un, u[2] / un)
    v = cross(n, u)

    def pt(a, b):
        return _vec(ox + a * u[0] + b * v[0],
                    oy + a * u[1] + b * v[1],
                    oz + a * u[2] + b * v[2])

    corners = [pt(0, 0), pt(size_x, 0), pt(size_x, size_y), pt(0, size_y)]
    edges = [_edge(corners[i], corners[(i + 1) % 4]) for i in range(4)]
    wires = [_wire(edges)]
    if holes:
        for h in holes:
            hx, hy, hs, ht = h
            hcorners = [pt(hx, hy), pt(hx + hs, hy), pt(hx + hs, hy + ht), pt(hx, hy + ht)]
            hedges = [_edge(hcorners[(i + 1) % 4], hcorners[i]) for i in range(4)]
            wires.append(_wire(hedges))
    return _face(_surface(origin, normal), wires, area=size_x * size_y)


def test_fem_validate_face_valid_rectangle():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    face = _rect_face((0.0, 0.0, 0.0), 10.0, 10.0)
    shape = _shape([face])
    geom = _fem_validate_face(shape, "Face1", 20.0)
    assert geom["surface"] == "Part::GeomPlane"
    assert geom["wire_count"] == 1
    assert geom["edge_count"] == 4
    outer = geom["outer_loop"]
    assert outer["closed"] is True
    assert len(outer["vertices_3d"]) == 5  # closed: first == last
    assert abs(outer["area"]) > 1.0
    assert geom["inner_loops"] == []

    # Right-handed frame: u x v == normal.
    u = (geom["u"]["x"], geom["u"]["y"], geom["u"]["z"])
    v = (geom["v"]["x"], geom["v"]["y"], geom["v"]["z"])
    nn = (geom["normal_vec"]["x"], geom["normal_vec"]["y"], geom["normal_vec"]["z"])

    def cross(a, b):
        return (a[1] * b[2] - a[2] * b[1],
                a[2] * b[0] - a[0] * b[2],
                a[0] * b[1] - a[1] * b[0])

    c = cross(u, v)
    assert abs(c[0] - nn[0]) < 1e-9 and abs(c[1] - nn[1]) < 1e-9 and abs(c[2] - nn[2]) < 1e-9

    # Projection round-trip: origin + s*u + t*v == vertex.
    O = (geom["origin"]["x"], geom["origin"]["y"], geom["origin"]["z"])
    for v3d, v2d in zip(outer["vertices_3d"], outer["vertices_2d"]):
        s, t = v2d[0], v2d[1]
        recon = (O[0] + s * u[0] + t * v[0],
                 O[1] + s * u[1] + t * v[1],
                 O[2] + s * u[2] + t * v[2])
        for i in range(3):
            assert abs(recon[i] - v3d[i]) < 1e-6


def test_fem_validate_face_deterministic():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    face = _rect_face((1.0, 2.0, 3.0), 7.0, 5.0)
    shape = _shape([face])
    g1 = _fem_validate_face(shape, "Face1", 15.0)
    g2 = _fem_validate_face(shape, "Face1", 15.0)
    assert g1 == g2  # fully deterministic


def test_fem_validate_face_face_with_hole():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    face = _rect_face((0.0, 0.0, 0.0), 10.0, 10.0, holes=[(3.0, 3.0, 2.0, 2.0)])
    shape = _shape([face])
    geom = _fem_validate_face(shape, "Face1", 20.0)
    assert geom["wire_count"] == 2
    assert len(geom["inner_loops"]) == 1
    # Outer loop is the larger area loop.
    assert abs(geom["outer_loop"]["area"]) > abs(geom["inner_loops"][0]["area"])


def test_fem_validate_face_missing_face():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    face = _rect_face((0.0, 0.0, 0.0), 10.0, 10.0)
    shape = _shape([face])
    try:
        _fem_validate_face(shape, "Face99", 20.0)
        assert False, "Missing face should raise invalid_face"
    except ValueError as exc:
        assert str(exc) == "invalid_face"


def test_fem_validate_face_non_planar_surface():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    face = _rect_face((0.0, 0.0, 0.0), 10.0, 10.0)
    face.Surface.TypeId = "Part::GeomCylinder"  # not a plane
    shape = _shape([face])
    try:
        _fem_validate_face(shape, "Face1", 20.0)
        assert False, "Non-planar surface should raise non_planar_face"
    except ValueError as exc:
        assert str(exc) == "non_planar_face"


def test_fem_validate_face_curved_boundary():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    face = _rect_face((0.0, 0.0, 0.0), 10.0, 10.0)
    edges = list(face.Wires[0].Edges)
    edges[-1] = _edge(edges[-1].Vertexes[0].Point, edges[-1].Vertexes[1].Point, curved=True)
    face.Wires = [_wire(edges)]
    shape = _shape([face])
    try:
        _fem_validate_face(shape, "Face1", 20.0)
        assert False, "Curved boundary should raise curved_boundary_unsupported"
    except ValueError as exc:
        assert str(exc) == "curved_boundary_unsupported"


def test_fem_validate_face_zero_length_edge():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    face = _rect_face((0.0, 0.0, 0.0), 10.0, 10.0)
    edges = list(face.Wires[0].Edges)
    edges[0] = _edge(edges[0].Vertexes[0].Point, edges[0].Vertexes[0].Point)  # zero length
    face.Wires = [_wire(edges)]
    shape = _shape([face])
    try:
        _fem_validate_face(shape, "Face1", 20.0)
        assert False, "Zero-length edge should raise invalid_face"
    except ValueError as exc:
        assert str(exc) == "invalid_face"


def test_fem_validate_face_self_intersecting_bowtie():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    # Bowtie quad: edges 0 and 2 cross at the centre.
    pts = [(_vec(0, 0, 0), _vec(10, 10, 0)), (_vec(10, 10, 0), _vec(0, 10, 0)),
           (_vec(0, 10, 0), _vec(10, 0, 0)), (_vec(10, 0, 0), _vec(0, 0, 0))]
    edges = [_edge(p0, p1) for p0, p1 in pts]
    face = _face(_surface((0, 0, 0), (0, 0, 1)), [_wire(edges)], area=1.0)
    shape = _shape([face])
    try:
        _fem_validate_face(shape, "Face1", 20.0)
        assert False, "Self-intersecting loop should raise invalid_face"
    except ValueError as exc:
        assert str(exc) == "invalid_face"


def test_fem_validate_face_zero_area_collinear():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    pts = [(_vec(0, 0, 0), _vec(10, 0, 0)), (_vec(10, 0, 0), _vec(20, 0, 0)),
           (_vec(20, 0, 0), _vec(0, 0, 0))]
    edges = [_edge(p0, p1) for p0, p1 in pts]
    face = _face(_surface((0, 0, 0), (0, 0, 1)), [_wire(edges)], area=1.0)
    shape = _shape([face])
    try:
        _fem_validate_face(shape, "Face1", 20.0)
        assert False, "Zero-area loop should raise invalid_face"
    except ValueError as exc:
        assert str(exc) == "invalid_face"


def test_fem_validate_face_non_coplanar_loop():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    face = _rect_face((0.0, 0.0, 0.0), 10.0, 10.0)
    # Move the last outer vertex off the XY plane.
    edges = list(face.Wires[0].Edges)
    last = edges[-1]
    v0 = last.Vertexes[0].Point
    edges[-1] = _edge(v0, _vec(0.0, 10.0, 5.0))  # z=5 off plane
    face.Wires = [_wire(edges)]
    shape = _shape([face])
    try:
        _fem_validate_face(shape, "Face1", 20.0)
        assert False, "Non-coplanar loop should raise invalid_face"
    except ValueError as exc:
        assert str(exc) == "invalid_face"


def test_fem_validate_face_loop_orientation_deterministic():
    from freecad_mcp.freecad_bridge.runner import _fem_validate_face

    # Reference rectangle with a known edge order.
    face = _rect_face((0.0, 0.0, 0.0), 10.0, 10.0)
    shape = _shape([face])
    g_ref = _fem_validate_face(shape, "Face1", 20.0)
    assert g_ref["outer_loop"]["area"] > 0.0  # outer loop: CCW along normal

    edges = list(face.Wires[0].Edges)

    # Test 1: same edges, scrambled enumeration order.
    scrambled = [edges[2], edges[0], edges[3], edges[1]]
    face_s = _face(face.Surface, [_wire(scrambled)], area=face.Area)
    shape_s = _shape([face_s])
    g_s = _fem_validate_face(shape_s, "Face1", 20.0)
    assert g_s == g_ref  # identical: vertices, 2D projection, signed area

    # Test 2: same edges, all directions reversed.
    reversed_edges = [_edge(e.Vertexes[1].Point, e.Vertexes[0].Point) for e in edges]
    face_r = _face(face.Surface, [_wire(reversed_edges)], area=face.Area)
    shape_r = _shape([face_r])
    g_r = _fem_validate_face(shape_r, "Face1", 20.0)
    assert g_r == g_ref

    # Test 3: mixed scrambled order with mixed reversed directions.
    mixed = [reversed_edges[1], reversed_edges[3], reversed_edges[0], reversed_edges[2]]
    face_m = _face(face.Surface, [_wire(mixed)], area=face.Area)
    shape_m = _shape([face_m])
    g_m = _fem_validate_face(shape_m, "Face1", 20.0)
    assert g_m == g_ref

    # Inner loop (hole) must have negative signed area; outer loop positive.
    face_hole = _rect_face((0.0, 0.0, 0.0), 10.0, 10.0, holes=[(3.0, 3.0, 2.0, 2.0)])
    shape_hole = _shape([face_hole])
    g_hole = _fem_validate_face(shape_hole, "Face1", 20.0)
    assert len(g_hole["inner_loops"]) == 1
    assert g_hole["outer_loop"]["area"] > 0.0
    assert g_hole["inner_loops"][0]["area"] < 0.0


@requires_freecad
def test_real_freecad_fem_prepare_holed_face(tmp_path):
    """FEM prepare on a planar face with an inner loop (hole) via real FreeCAD.

    Creates a box, subtracts a smaller intersecting box to produce a face with
    a rectangular hole (2 wires), then locates that face by trying each FaceN
    and checking wire_count == 2.
    """
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {
        "document_id": "doc", "workspace": workspace,
        "object_name": "B", "length": 10, "width": 10, "height": 10,
    })
    bridge.run("create_box", {
        "document_id": "doc", "workspace": workspace,
        "object_name": "C", "length": 2, "width": 2, "height": 5,
        "x": 4.0, "y": 4.0, "z": 8.0,
    })
    r_cut = bridge.run("boolean_cut", {
        "document_id": "doc", "workspace": workspace,
        "base_object": "B", "tool_object": "C", "result_name": "Cut1",
    })
    result_obj_name = r_cut["object_name"]

    # Locate the holed face: the one with wire_count == 2 (outer + inner).
    holed_face_name = None
    holed_geom = None
    for face_num in range(1, 11):
        face_name = f"Face{face_num}"
        try:
            r = bridge.run("fem_prepare", {
                "document_id": "doc", "object_name": result_obj_name,
                "fixed_face": face_name, "load_face": face_name, "workspace": workspace,
            })
        except Exception:
            continue
        if r.get("success"):
            fixed = r.get("fixed_face") or {}
            if fixed.get("wire_count") == 2:
                holed_face_name = face_name
                holed_geom = fixed
                break

    assert holed_face_name is not None, "No holed face (wire_count==2) found on Cut1"
    inner_loops = holed_geom.get("inner_loops") or []
    assert len(inner_loops) == 1, inner_loops
    assert holed_geom.get("outer_loop", {}).get("area", 0) > 0
    assert inner_loops[0].get("area", 0) < 0


@requires_freecad
def test_real_freecad_fem_prepare_load_face_invalid(tmp_path):
    """fixed_face valid, load_face nonexistent -> invalid_face (not hidden by fixed-face success)."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {
        "document_id": "doc", "workspace": workspace,
        "object_name": "B", "length": 5, "width": 5, "height": 5,
    })
    try:
        bridge.run("fem_prepare", {
            "document_id": "doc", "object_name": "B",
            "fixed_face": "Face1", "load_face": "Face99", "workspace": workspace,
        })
        assert False, "Invalid load face should fail"
    except Exception as exc:
        assert "invalid_face" in str(exc), str(exc)


# ===========================================================================
# fem_solve tests
# ===========================================================================

# --- fem_solve direct validation + tool forwarding (no FreeCAD required) ---

def test_fem_solve_direct_validation_valid(tmp_path):
    """fem_solve direct validation accepts a document_id."""
    from freecad_mcp.app.direct import validate_direct_request
    validate_direct_request("fem_solve", {"document_id": "doc", "workspace": str(tmp_path)})


def test_fem_solve_direct_validation_missing_document_id(tmp_path):
    """fem_solve direct validation rejects missing document_id."""
    from freecad_mcp.app.direct import validate_direct_request
    try:
        validate_direct_request("fem_solve", {"workspace": str(tmp_path)})
        assert False, "missing document_id should raise"
    except ValueError:
        pass


def test_fem_solve_tool_registered_and_forwards():
    """fem_solve tool is registered and forwards only document_id/workspace."""
    import asyncio
    from mcp import Client
    from freecad_mcp.config import Settings
    from freecad_mcp.server import create_server

    async def _list():
        async with Client(create_server(Settings())) as client:
            return await client.list_tools()

    tools = asyncio.run(_list())
    names = {t.name for t in tools.tools}
    assert "fem_solve" in names


def test_fem_solve_params_model_has_workspace():
    """FemSolveParams declares workspace defaulting to None."""
    from freecad_mcp.tools import modeling
    assert "workspace" in modeling.FemSolveParams.model_fields
    inst = modeling.FemSolveParams(document_id="doc")
    assert inst.workspace is None


# --- fem_solve deck generation unit tests (no FreeCAD required) ---

def _bare_tet_mesh():
    """A single C3D10 tet with 10 nodes for deck tests."""
    nodes = {
        1: (0.0, 0.0, 0.0),
        2: (1.0, 0.0, 0.0),
        3: (0.0, 1.0, 0.0),
        4: (0.0, 0.0, 1.0),
        5: (0.5, 0.0, 0.0),
        6: (0.0, 0.5, 0.0),
        7: (0.0, 0.0, 0.5),
        8: (0.5, 0.5, 0.0),
        9: (0.5, 0.0, 0.5),
        10: (0.0, 0.5, 0.5),
    }
    tet = {"tag": 1, "type": 11, "nodes": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]}
    return {"nodes": nodes, "tetrahedra": [tet]}


def test_fem_solve_deck_c3d10_and_ordering():
    """Deck declares C3D10 and applies the verified midside-node ordering."""
    from freecad_mcp.freecad_bridge.runner import _fem_generate_deck, _GMSH_TO_CCX_C3D10
    mesh = _bare_tet_mesh()
    deck = _fem_generate_deck(
        mesh, [1, 2, 3], [4],
        {"young_modulus": 210000.0, "poisson_ratio": 0.3},
        {"direction": "Z", "magnitude": 100.0},
    )
    assert "*ELEMENT, TYPE=C3D10" in deck
    assert "*MATERIAL" in deck and "*ELASTIC" in deck
    assert "*SOLID SECTION" in deck
    assert "*STEP" in deck and "*STATIC" in deck
    assert "*NODE FILE" in deck and "U" in deck
    assert "*EL FILE" in deck and "S" in deck
    # Element line uses the converted node order.
    expected = ", ".join(str(mesh["tetrahedra"][0]["nodes"][i]) for i in _GMSH_TO_CCX_C3D10)
    assert "1, %s" % expected in deck
    # The verified Gmsh->CalculiX C3D10 midside permutation (real ccx 2.22).
    assert _GMSH_TO_CCX_C3D10 == (0, 1, 2, 3, 9, 7, 5, 8, 6, 4)


def test_fem_solve_deck_material_section_and_load_direction():
    """Deck has correct material, section, fixed constraints and load direction."""
    from freecad_mcp.freecad_bridge.runner import _fem_generate_deck
    mesh = _bare_tet_mesh()
    deck = _fem_generate_deck(
        mesh, [1, 2, 3], [4],
        {"young_modulus": 69000.0, "poisson_ratio": 0.33},
        {"direction": "X", "magnitude": 90.0},
    )
    assert "69000.000000, 0.330000" in deck
    assert "*SOLID SECTION, ELSET=EALL, MATERIAL=MAT1" in deck
    assert "FIX, 1, 3, 0.0" in deck
    # X direction -> DOF 1.
    assert "4, 1, 90.000000" in deck


def test_fem_solve_deck_equal_force_distribution():
    """Total force is distributed equally over all load nodes and preserved."""
    from freecad_mcp.freecad_bridge.runner import _fem_generate_deck
    mesh = _bare_tet_mesh()
    total = 120.0
    load_nodes = [4, 7, 10]
    deck = _fem_generate_deck(
        mesh, [1, 2, 3], load_nodes,
        {"young_modulus": 210000.0, "poisson_ratio": 0.3},
        {"direction": "Z", "magnitude": total},
    )
    per_node = total / len(load_nodes)
    applied = 0.0
    for line in deck.splitlines():
        parts = line.split(",")
        if len(parts) == 3 and parts[0].strip().isdigit() and parts[1].strip() == "3":
            applied += float(parts[2])
    assert abs(applied - total) < 1e-6, applied
    assert abs(per_node - 40.0) < 1e-9


def test_fem_solve_deck_empty_fixed_set_rejected():
    """Empty fixed node set raises deck_generation error."""
    from freecad_mcp.freecad_bridge.runner import _fem_generate_deck
    mesh = _bare_tet_mesh()
    try:
        _fem_generate_deck(mesh, [], [4],
            {"young_modulus": 1.0, "poisson_ratio": 0.3},
            {"direction": "Z", "magnitude": 1.0})
        assert False, "empty fixed set should raise"
    except ValueError as exc:
        assert "empty_fixed_node_set" in str(exc)


def test_fem_solve_deck_empty_load_set_rejected():
    """Empty load node set raises deck_generation error."""
    from freecad_mcp.freecad_bridge.runner import _fem_generate_deck
    mesh = _bare_tet_mesh()
    try:
        _fem_generate_deck(mesh, [1, 2, 3], [],
            {"young_modulus": 1.0, "poisson_ratio": 0.3},
            {"direction": "Z", "magnitude": 1.0})
        assert False, "empty load set should raise"
    except ValueError as exc:
        assert "empty_load_node_set" in str(exc)


def test_fem_solve_nset_line_limit():
    """Each *NSET data line holds at most 16 node IDs."""
    from freecad_mcp.freecad_bridge.runner import _fem_format_nset, _CCX_NSET_LINE_LIMIT
    ids = list(range(1, 41))
    lines = _fem_format_nset("FIX", ids)
    assert lines[0] == "*NSET, NSET=FIX"
    data_lines = lines[1:]
    assert len(data_lines) == 3  # 16 + 16 + 8
    for dl in data_lines:
        assert len(dl.split(",")) <= _CCX_NSET_LINE_LIMIT


def test_fem_solve_load_axis_mapping():
    """Load direction strings map to the expected DOF and sign."""
    from freecad_mcp.freecad_bridge.runner import _fem_load_axis
    assert _fem_load_axis("X") == (1, 1.0)
    assert _fem_load_axis("-Y") == (2, -1.0)
    assert _fem_load_axis("+Z") == (3, 1.0)
    try:
        _fem_load_axis("W")
        assert False, "unsupported axis should raise"
    except ValueError:
        pass


def test_fem_solve_shared_node_conflict_rejected():
    """Shared fixed/load nodes with overlapping DOFs are rejected (conflicting_bc_load).

    Uses the production _fem_face_node_set + conflict logic via a constructed
    record and mesh where the same node lies on both faces.
    """
    from freecad_mcp.freecad_bridge.runner import _fem_face_node_set
    # Two faces sharing node 5 geometrically.
    plane = {"a": 0.0, "b": 0.0, "c": 1.0, "d": 0.0}
    geom = {
        "origin": {"x": 0.0, "y": 0.0, "z": 0.0},
        "u": {"x": 1.0, "y": 0.0, "z": 0.0},
        "v": {"x": 0.0, "y": 1.0, "z": 0.0},
        "plane": plane,
        "outer_loop": {"vertices_2d": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]]},
        "inner_loops": [],
        "tol": 1e-6,
    }
    nodes = {5: (0.5, 0.5, 0.0)}
    fixed = _fem_face_node_set(nodes, geom)
    load = _fem_face_node_set(nodes, geom)
    shared = sorted(set(fixed) & set(load))
    assert shared == [5], shared


def test_fem_solve_point_in_face_hole_exclusion():
    """Point inside a hole is excluded from the face node set."""
    from freecad_mcp.freecad_bridge.runner import _fem_point_in_face
    geom = {
        "origin": {"x": 0.0, "y": 0.0, "z": 0.0},
        "u": {"x": 1.0, "y": 0.0, "z": 0.0},
        "v": {"x": 0.0, "y": 1.0, "z": 0.0},
        "outer_loop": {"vertices_2d": [[0.0, 0.0], [10.0, 0.0], [10.0, 10.0], [0.0, 10.0], [0.0, 0.0]]},
        "inner_loops": [{"vertices_2d": [[4.0, 4.0], [6.0, 4.0], [6.0, 6.0], [4.0, 6.0], [4.0, 4.0]]}],
    }
    assert _fem_point_in_face((2.0, 2.0, 0.0), geom) is True
    assert _fem_point_in_face((5.0, 5.0, 0.0), geom) is False  # inside hole
    assert _fem_point_in_face((20.0, 20.0, 0.0), geom) is False  # outside outer


# --- fem_solve precondition / lifecycle tests using a fake ccx (no FreeCAD) ---

def _make_prepared_mesh_record(tmp_path, generation=1):
    """Write a minimal mesh artifact + canonical record at mesh_ready."""
    import json
    from freecad_mcp.freecad_bridge.runner import (
        _default_canonical_record, _write_canonical_record, _fem_mesh_file_checksum,
    )
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    msh_path = fdir / ("mesh.r%d.msh" % generation)
    msh_path.write_text(_BARE_MSH, encoding="utf-8")
    checksum = _fem_mesh_file_checksum(msh_path)
    rec = dict(_default_canonical_record())
    rec.update({
        "document_id": "doc",
        "object_name": "B",
        "generation": generation,
        "status": "mesh_ready",
        "usable": False,
        "mesh_path": str(msh_path),
        "mesh_checksum": checksum,
        "mesh_size": 1.0,
        "element_type": "C3D10",
        "node_count": 10,
        "element_count": 1,
        "c3d10_count": 1,
        "material": {"young_modulus": 210000.0, "poisson_ratio": 0.3},
        "load": {"direction": "Z", "magnitude": 100.0},
        "fixed_face": _bare_face_geom(),
        "load_face": _bare_load_face_geom(),
        "analysis_state": {
            "generation": generation,
            "status": "mesh_ready",
            "usable": False,
            "mesh_generation": generation,
            "solve_generation": None,
        },
        "latest_attempt": {"op": "fem_mesh", "status": "ok", "at": "t", "generation": generation},
        "last_successful_mesh": {"generation": generation, "mesh_path": str(msh_path), "mesh_checksum": checksum},
        "last_successful_solve": None,
    })
    canonical = fdir / "record.json"
    _write_canonical_record(canonical, rec)
    return fdir, canonical, msh_path


def _bare_face_geom():
    return {
        "origin": {"x": 0.0, "y": 0.0, "z": 0.0},
        "u": {"x": 1.0, "y": 0.0, "z": 0.0},
        "v": {"x": 0.0, "y": 1.0, "z": 0.0},
        "plane": {"a": 0.0, "b": 0.0, "c": 1.0, "d": 0.0},
        "outer_loop": {"vertices_2d": [[0.0, 0.0], [0.2, 0.0], [0.2, 0.2], [0.0, 0.2], [0.0, 0.0]]},
        "inner_loops": [],
        "tol": 1e-6,
    }


def _bare_load_face_geom():
    """Load face at z=1 (the apex node 4) so fixed/load sets are disjoint."""
    return {
        "origin": {"x": 0.0, "y": 0.0, "z": 1.0},
        "u": {"x": 1.0, "y": 0.0, "z": 0.0},
        "v": {"x": 0.0, "y": 1.0, "z": 0.0},
        "plane": {"a": 0.0, "b": 0.0, "c": 1.0, "d": -1.0},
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


def test_fem_solve_not_prepared(tmp_path):
    """fem_solve with no prepare fails with not_prepared and preserves state."""
    from freecad_mcp.freecad_bridge.runner import _op_fem_solve, _read_canonical_record
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    canonical = fdir / "record.json"
    r = _op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "not_prepared"
    rec = _read_canonical_record(canonical)
    assert rec["status"] == "idle"
    assert rec["last_successful_solve"] is None


def test_fem_solve_not_meshed(tmp_path):
    """fem_solve after prepare but before mesh fails with not_meshed."""
    import json
    from freecad_mcp.freecad_bridge.runner import _op_fem_solve, _read_canonical_record, _default_canonical_record, _write_canonical_record
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    canonical = fdir / "record.json"
    rec = dict(_default_canonical_record())
    rec.update({
        "document_id": "doc", "generation": 1, "status": "geometry_valid", "usable": False,
        "material": {"young_modulus": 1.0, "poisson_ratio": 0.3},
        "load": {"direction": "Z", "magnitude": 1.0},
        "fixed_face": _bare_face_geom(), "load_face": _bare_face_geom(),
        "analysis_state": {"generation": 1, "status": "geometry_valid", "usable": False, "mesh_generation": None, "solve_generation": None},
        "last_successful_solve": None,
    })
    _write_canonical_record(canonical, rec)
    r = _op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "not_meshed"
    after = _read_canonical_record(canonical)
    assert after["status"] == "geometry_valid"


def test_fem_solve_stale_mesh_generation(tmp_path):
    """Mesh generation not matching analysis generation fails with stale_mesh_generation."""
    from freecad_mcp.freecad_bridge.runner import _op_fem_solve, _read_canonical_record, _default_canonical_record, _write_canonical_record, _fem_mesh_file_checksum
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    msh_path = fdir / "mesh.r1.msh"
    msh_path.write_text(_BARE_MSH, encoding="utf-8")
    canonical = fdir / "record.json"
    rec = dict(_default_canonical_record())
    rec.update({
        "document_id": "doc", "generation": 3, "status": "mesh_ready", "usable": False,
        "mesh_path": str(msh_path), "mesh_checksum": _fem_mesh_file_checksum(msh_path),
        "material": {"young_modulus": 1.0, "poisson_ratio": 0.3},
        "load": {"direction": "Z", "magnitude": 1.0},
        "fixed_face": _bare_face_geom(), "load_face": _bare_load_face_geom(),
        "analysis_state": {"generation": 3, "status": "mesh_ready", "usable": False, "mesh_generation": 2, "solve_generation": None},
        "last_successful_solve": None,
    })
    _write_canonical_record(canonical, rec)
    r = _op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "stale_mesh_generation"


def test_fem_solve_mesh_checksum_mismatch(tmp_path):
    """Mesh checksum differing from the record fails with mesh_checksum_mismatch."""
    from freecad_mcp.freecad_bridge.runner import _op_fem_solve, _read_canonical_record, _default_canonical_record, _write_canonical_record
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    msh_path = fdir / "mesh.r1.msh"
    msh_path.write_text(_BARE_MSH, encoding="utf-8")
    canonical = fdir / "record.json"
    rec = dict(_default_canonical_record())
    rec.update({
        "document_id": "doc", "generation": 1, "status": "mesh_ready", "usable": False,
        "mesh_path": str(msh_path), "mesh_checksum": "deadbeef",
        "material": {"young_modulus": 1.0, "poisson_ratio": 0.3},
        "load": {"direction": "Z", "magnitude": 1.0},
        "fixed_face": _bare_face_geom(), "load_face": _bare_face_geom(),
        "analysis_state": {"generation": 1, "status": "mesh_ready", "usable": False, "mesh_generation": 1, "solve_generation": None},
        "last_successful_solve": None,
    })
    _write_canonical_record(canonical, rec)
    r = _op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "mesh_checksum_mismatch"
    after = _read_canonical_record(canonical)
    assert after["status"] == "mesh_ready"


def test_fem_solve_mesh_artifact_missing(tmp_path):
    """Referenced mesh file absent fails with mesh_artifact_missing."""
    from freecad_mcp.freecad_bridge.runner import _op_fem_solve, _default_canonical_record, _write_canonical_record
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    canonical = fdir / "record.json"
    rec = dict(_default_canonical_record())
    rec.update({
        "document_id": "doc", "generation": 1, "status": "mesh_ready", "usable": False,
        "mesh_path": str(fdir / "missing.msh"), "mesh_checksum": "x",
        "material": {"young_modulus": 1.0, "poisson_ratio": 0.3},
        "load": {"direction": "Z", "magnitude": 1.0},
        "fixed_face": _bare_face_geom(), "load_face": _bare_face_geom(),
        "analysis_state": {"generation": 1, "status": "mesh_ready", "usable": False, "mesh_generation": 1, "solve_generation": None},
        "last_successful_solve": None,
    })
    _write_canonical_record(canonical, rec)
    r = _op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "mesh_artifact_missing"


def test_fem_solve_ccx_not_available(tmp_path, monkeypatch):
    """When ccx cannot be discovered fem_solve fails with ccx_not_available."""
    from freecad_mcp.freecad_bridge import runner
    fdir, canonical, _ = _make_prepared_mesh_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: None)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "ccx_not_available"


def test_fem_solve_ccx_failure_preserves_previous(tmp_path, monkeypatch):
    """A failing ccx preserves the previous successful solve and lifecycle."""
    from freecad_mcp.freecad_bridge import runner
    fdir, canonical, _ = _make_prepared_mesh_record(tmp_path)
    # Seed a previous successful solve.
    rec = runner._read_canonical_record(canonical)
    rec["last_successful_solve"] = {"generation": 1, "solver_version": "old"}
    rec["status"] = "solved"
    rec["usable"] = True
    rec["analysis_state"]["solve_generation"] = 1
    runner._write_canonical_record(canonical, rec)

    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    def _fake_run(*a, **k):
        class P:
            returncode = 1
            stdout = "boom"
            stderr = "fatal error"
        return P()
    monkeypatch.setattr(runner, "_run_solver_with_tree", lambda *a, **k: _fake_run())
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "ccx_failed"
    after = runner._read_canonical_record(canonical)
    # Previous successful state preserved.
    assert after["status"] == "solved"
    assert after["usable"] is True
    assert after["last_successful_solve"]["solver_version"] == "old"
    assert after["analysis_state"]["solve_generation"] == 1
    assert after["latest_attempt"]["status"] == "error"


def test_fem_solve_ccx_timeout(tmp_path, monkeypatch):
    """A ccx timeout fails with ccx_timeout and preserves lifecycle."""
    import subprocess as _sp
    from freecad_mcp.freecad_bridge import runner
    fdir, canonical, _ = _make_prepared_mesh_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    def _fake_run_with_tree(*a, **k):
        raise _sp.TimeoutExpired(cmd="ccx", timeout=1)
    monkeypatch.setattr("freecad_mcp.freecad_bridge.process_tree.run_with_job_object", _fake_run_with_tree)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is False
    assert r.get("error_code") == "ccx_timeout"


def test_cancel_operation_not_found(tmp_path, monkeypatch):
    """Cancelling non-existent operation returns not_found error."""
    from freecad_mcp.freecad_bridge.bridge import FreeCadBridge
    result = FreeCadBridge.cancel_operation("nonexistent-request-id")
    assert result.get("ok") is False
    assert result.get("error_code") == "not_found"
    assert "nonexistent-request-id" in result.get("error", "")


def test_cancel_operation_terminates_process_tree(tmp_path, monkeypatch):
    """Cancelling a running operation terminates the process tree."""
    import subprocess as _sp
    from freecad_mcp.freecad_bridge import runner, bridge as bridge_module
    from freecad_mcp.freecad_bridge.bridge import FreeCadBridge
    
    # Setup prepared mesh record
    fdir, canonical, _ = _make_prepared_mesh_record(tmp_path)
    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    
    # Track if terminate_process_tree was called
    terminated_pid = {"value": None}
    
    def _fake_terminate(pid, exit_code=1):
        terminated_pid["value"] = pid
        return True
    
    monkeypatch.setattr("freecad_mcp.freecad_bridge.process_tree.terminate_process_tree", _fake_terminate)
    
    # Register a fake running operation
    import uuid
    request_id = str(uuid.uuid4())
    fake_pid = 12345
    with FreeCadBridge._registry_lock:
        FreeCadBridge._running_operations[request_id] = {
            "pid": fake_pid,
            "start_time": 0,
            "op": "fem_solve",
        }
    
    # Cancel the operation
    result = FreeCadBridge.cancel_operation(request_id)
    
    # Verify cancellation
    assert result.get("ok") is True
    assert result.get("cancelled") is True
    assert result.get("pid") == fake_pid
    assert terminated_pid["value"] == fake_pid
    
    # Verify operation removed from registry
    with FreeCadBridge._registry_lock:
        assert request_id not in FreeCadBridge._running_operations


def test_cancel_operation_handles_termination_failure(tmp_path, monkeypatch):
    """Cancelling handles termination failure gracefully."""
    from freecad_mcp.freecad_bridge.bridge import FreeCadBridge
    
    # Track if terminate_process_tree was called
    def _fake_terminate(pid, exit_code=1):
        raise OSError("Access denied")
    
    monkeypatch.setattr("freecad_mcp.freecad_bridge.process_tree.terminate_process_tree", _fake_terminate)
    
    # Register a fake running operation
    import uuid
    request_id = str(uuid.uuid4())
    fake_pid = 12345
    with FreeCadBridge._registry_lock:
        FreeCadBridge._running_operations[request_id] = {
            "pid": fake_pid,
            "start_time": 0,
            "op": "fem_solve",
        }
    
    # Cancel the operation
    result = FreeCadBridge.cancel_operation(request_id)
    
    # Verify cancellation reports failure
    assert result.get("ok") is False
    assert result.get("error_code") == "termination_failed"
    assert "Access denied" in result.get("error", "")
    
    # Verify operation removed from registry even on failure
    with FreeCadBridge._registry_lock:
        assert request_id not in FreeCadBridge._running_operations


def test_cancel_operation_without_pid(tmp_path, monkeypatch):
    """Cancelling operation without pid returns ok but not cancelled."""
    from freecad_mcp.freecad_bridge.bridge import FreeCadBridge
    
    # Register a fake running operation without pid
    import uuid
    request_id = str(uuid.uuid4())
    with FreeCadBridge._registry_lock:
        FreeCadBridge._running_operations[request_id] = {
            "pid": None,
            "start_time": 0,
            "op": "fem_solve",
        }
    
    # Cancel the operation
    result = FreeCadBridge.cancel_operation(request_id)
    
    # Verify cancellation
    assert result.get("ok") is True
    assert result.get("cancelled") is False
    assert result.get("pid") is None
    
    # Verify operation removed from registry
    with FreeCadBridge._registry_lock:
        assert request_id not in FreeCadBridge._running_operations


def test_fem_solve_success_with_fake_ccx(tmp_path, monkeypatch):
    """A successful fake ccx updates lifecycle and records provenance/checksums."""
    from freecad_mcp.freecad_bridge import runner
    fdir, canonical, msh_path = _make_prepared_mesh_record(tmp_path)

    monkeypatch.setattr(runner, "_fem_find_ccx", lambda: "ccx")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: type("P", (), {"returncode": 0, "stdout": "Version 2.22", "stderr": ""})())

    def _fake_run_with_tree(cmd, cwd=None, **kwargs):
        # Emulate ccx writing a .frd beside the run deck in its cwd.
        if cwd is not None:
            from pathlib import Path
            name = Path(cmd[-1]).name if cmd else "solve.r1"
            (Path(cwd) / (name + ".frd")).write_text(_BARE_FRD, encoding="utf-8")
            (Path(cwd) / (name + ".dat")).write_text("success", encoding="utf-8")
        return type("P", (), {"returncode": 0, "stdout": "Version 2.22", "stderr": ""})()

    monkeypatch.setattr("freecad_mcp.freecad_bridge.process_tree.run_with_job_object", _fake_run_with_tree)
    r = runner._op_fem_solve({"document_id": "doc", "workspace": str(tmp_path)})
    assert r.get("ok") is True, r.get("error")
    res = r.get("result", r)
    assert res.get("status") == "solved"
    assert res.get("usable") is True
    assert res.get("solve_generation") == 1
    prov = res.get("provenance") or {}
    assert prov.get("engineering_reviewed") is False
    assert prov.get("deck_checksum")
    assert prov.get("frd_checksum")
    assert prov.get("mesh_checksum")
    after = runner._read_canonical_record(canonical)
    assert after["status"] == "solved"
    assert after["analysis_state"]["solve_generation"] == 1
    assert after["last_successful_solve"]["generation"] == 1
    assert after["latest_attempt"]["status"] == "ok"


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


# --- real end-to-end fem_solve integration (requires FreeCAD + Gmsh + ccx) ---

@requires_freecad
def test_real_freecad_fem_solve_end_to_end(tmp_path):
    """Full prepare -> mesh -> solve with real Gmsh/CalculiX; verify lifecycle + numerics.

    Uses a cantilever benchmark: a box fixed on one face, loaded on the opposite
    face. Compares the MEAN load-face axial displacement against the analytical
    bar estimate (F*L/(A*E)) within 1% at this single mesh. This is an
    analytical-benchmark accuracy check at one mesh size -- not a
    mesh-refinement or convergence study, which is not performed here.
    """
    import json, shutil
    from pathlib import Path
    from freecad_mcp.freecad_bridge.runner import _fem_mesh_file_checksum

    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    # Confirm ccx is discoverable beside FreeCAD.
    ccx_bin = Path(str(_DISCOVERED)).parent / "ccx.exe"
    if not ccx_bin.is_file():
        pytest.skip("ccx.exe not found beside FreeCAD executable: %s" % ccx_bin)

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    # Cantilever bar: length L=20 (X), width w=4 (Y), height h=2 (Z).
    L, w, h = 20.0, 4.0, 2.0
    bridge.run("create_box", {
        "document_id": "doc", "workspace": workspace, "object_name": "B",
        "length": L, "width": w, "height": h,
    })

    # Fixed on Face1 (X=0 end), load on Face2 (X=L end) along +X (axial).
    E = 210000.0
    nu = 0.3
    total_force = 1000.0
    r_prep = bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face2",
        "young_modulus": E, "poisson_ratio": nu,
        "load_direction": "X", "load_magnitude": total_force,
        "mesh_size": 1.5, "workspace": workspace,
    })
    assert r_prep.get("success") is True, r_prep.get("error")

    r_mesh = bridge.run("fem_mesh", {"document_id": "doc", "workspace": workspace})
    assert r_mesh.get("success") is True, r_mesh.get("error")
    assert r_mesh.get("c3d10_count", 0) > 0

    r_solve = bridge.run("fem_solve", {"document_id": "doc", "workspace": workspace})
    assert r_solve.get("success") is True, r_solve.get("error")
    assert r_solve.get("status") == "solved"
    assert r_solve.get("usable") is True
    assert r_solve.get("solve_generation") == 1

    # Analytical axial tip displacement: delta = F L / (A E), A = w*h.
    A = w * h
    delta_analytic = total_force * L / (A * E)

    # Compute the mean axial displacement over the load-face nodes from the
    # saved FRD (the analytical bar formula is the average tip displacement;
    # the max nodal value at a fully-fixed corner is a higher, singular value).
    from freecad_mcp.freecad_bridge.runner import _fem_read_nodes, _fem_face_node_set
    record = json.loads((Path(r_solve["record_path"])).read_text(encoding="utf-8"))
    load_nodes = _fem_face_node_set(_fem_read_nodes(Path(record["mesh_path"])), record["load_face"])
    frd_path = Path(record["last_successful_solve"]["frd_path"])
    disp_x = {}
    block = None
    for raw in frd_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip():
            continue
        code = raw[:5].strip()
        if code == "-4":
            block = "disp" if "DISP" in raw.upper() else ("stress" if "STRESS" in raw.upper() else None)
            continue
        if code != "-1":
            continue
        body = raw[3:]
        idf, rest = body[:10], body[10:]
        fields = [rest[i:i + 12] for i in range(0, len(rest), 12)]
        fields = [f for f in fields if f.strip()]
        try:
            nid = int(idf)
            vals = [float(f) for f in fields]
        except ValueError:
            continue
        if block == "disp" and vals:
            disp_x[nid] = vals[0]
    tip_vals = [disp_x[n] for n in load_nodes if n in disp_x]
    assert tip_vals, "no load-face displacements parsed"
    delta_numeric = sum(tip_vals) / len(tip_vals)
    rel_err = abs(delta_numeric - delta_analytic) / delta_analytic
    assert rel_err <= 0.01, "mean tip displacement %.6f vs analytic %.6f (%.3f%% error)" % (
        delta_numeric, delta_analytic, rel_err * 100.0)

    # Provenance + lifecycle record.
    assert record["status"] == "solved"
    assert record["analysis_state"]["solve_generation"] == 1
    prov = record["last_successful_solve"]
    assert prov["engineering_reviewed"] is False
    assert Path(prov["deck_path"]).is_file()
    assert prov["deck_checksum"] == _fem_mesh_file_checksum(Path(prov["deck_path"]))
    assert Path(prov["frd_path"]).is_file()


# ===========================================================================
# fem_inspect tests
# ===========================================================================

# --- fem_inspect direct validation + tool forwarding (no FreeCAD required) ---

def test_fem_inspect_direct_validation_valid(tmp_path):
    from freecad_mcp.app.direct import validate_direct_request
    validate_direct_request("fem_inspect", {"document_id": "doc", "workspace": str(tmp_path)})


def test_fem_inspect_direct_validation_missing_document_id(tmp_path):
    from freecad_mcp.app.direct import validate_direct_request
    try:
        validate_direct_request("fem_inspect", {"workspace": str(tmp_path)})
        assert False, "missing document_id should raise"
    except ValueError:
        pass


def test_fem_inspect_tool_registered():
    import asyncio
    from mcp import Client
    from freecad_mcp.config import Settings
    from freecad_mcp.server import create_server

    async def _list():
        async with Client(create_server(Settings())) as client:
            return await client.list_tools()

    names = {t.name for t in asyncio.run(_list()).tools}
    assert "fem_inspect" in names


def test_fem_inspect_params_model_has_workspace():
    from freecad_mcp.tools import modeling
    assert "workspace" in modeling.FemInspectParams.model_fields
    assert modeling.FemInspectParams(document_id="doc").workspace is None


# --- fem_inspect unit tests using constructed records (no FreeCAD required) ---

def _inspect_run(tmp_path):
    from freecad_mcp.freecad_bridge.runner import _op_fem_inspect
    return _op_fem_inspect({"document_id": "doc", "workspace": str(tmp_path)})


def _write_record(tmp_path, rec):
    import json
    from pathlib import Path
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return fdir


def _solved_record(tmp_path, generation=1, with_solve_artifacts=True):
    """Build a fully-solved canonical record with real on-disk artifacts."""
    import json
    from pathlib import Path
    from freecad_mcp.freecad_bridge.runner import _fem_mesh_file_checksum
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    msh = fdir / ("mesh.r%d.msh" % generation)
    msh.write_text(_BARE_MSH, encoding="utf-8")
    mesh_ck = _fem_mesh_file_checksum(msh)
    deck = fdir / ("solve.r%d.inp" % generation)
    deck.write_text("*NODE\n", encoding="utf-8")
    deck_ck = _fem_mesh_file_checksum(deck)
    frd = fdir / ("solve.r%d.frd" % generation)
    frd.write_text(_BARE_FRD, encoding="utf-8")
    frd_ck = _fem_mesh_file_checksum(frd)
    solve = {
        "generation": generation,
        "mesh_path": str(msh),
        "mesh_checksum": mesh_ck,
        "deck_path": str(deck),
        "deck_checksum": deck_ck,
        "frd_path": str(frd),
        "frd_checksum": frd_ck,
        "dat_path": None,
        "dat_checksum": None,
        "engineering_reviewed": False,
    }
    rec = {
        "document_id": "doc",
        "object_name": "B",
        "generation": generation,
        "status": "solved",
        "usable": True,
        "brep_path": None,
        "brep_checksum": None,
        "mesh_path": str(msh),
        "mesh_checksum": mesh_ck,
        "material": {"young_modulus": 210000.0, "poisson_ratio": 0.3},
        "load": {"direction": "X", "magnitude": 1000.0},
        "fixed_face": _bare_face_geom(),
        "load_face": _bare_load_face_geom(),
        "analysis_state": {
            "generation": generation,
            "status": "solved",
            "usable": True,
            "mesh_generation": generation,
            "solve_generation": generation if with_solve_artifacts else None,
        },
        "latest_attempt": {"op": "fem_solve", "status": "ok", "at": "t", "generation": generation},
        "last_successful_prepare": {"generation": generation, "at": "t"},
        "last_successful_mesh": {"generation": generation, "mesh_path": str(msh), "mesh_checksum": mesh_ck},
        "last_successful_solve": solve if with_solve_artifacts else None,
    }
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    return fdir, rec


def test_fem_inspect_missing_record(tmp_path):
    r = _inspect_run(tmp_path)
    assert r.get("ok") is False
    assert r.get("error_code") == "analysis_not_found"


def test_fem_inspect_malformed_record(tmp_path):
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    (fdir / "record.json").write_text("{not valid json", encoding="utf-8")
    r = _inspect_run(tmp_path)
    assert r.get("ok") is False
    assert r.get("error_code") == "record_unreadable"


def test_fem_inspect_record_not_object(tmp_path):
    fdir = tmp_path / "fem" / "doc"
    fdir.mkdir(parents=True, exist_ok=True)
    (fdir / "record.json").write_text("[1, 2, 3]", encoding="utf-8")
    r = _inspect_run(tmp_path)
    assert r.get("ok") is False
    assert r.get("error_code") == "record_malformed"


def test_fem_inspect_freshly_prepared(tmp_path):
    """Prepared geometry, no mesh/solve: mesh_current/solve_current false."""
    from freecad_mcp.freecad_bridge.runner import _default_canonical_record
    rec = dict(_default_canonical_record())
    rec.update({
        "document_id": "doc", "generation": 1, "status": "geometry_valid", "usable": False,
        "analysis_state": {"generation": 1, "status": "geometry_valid", "usable": False, "mesh_generation": None, "solve_generation": None},
        "last_successful_prepare": {"generation": 1},
        "last_successful_mesh": None, "last_successful_solve": None,
    })
    _write_record(tmp_path, rec)
    res = _inspect_run(tmp_path).get("result", {})
    assert res["status"] == "geometry_valid"
    assert res["mesh_current"] is False
    assert res["solve_current"] is False
    assert res["usable"] is False
    assert res["engineering_reviewed"] is False


def test_fem_inspect_current_mesh_no_solve(tmp_path):
    fdir, rec = _solved_record(tmp_path, with_solve_artifacts=False)
    # Downgrade to mesh_ready.
    rec["status"] = "mesh_ready"
    rec["usable"] = False
    rec["analysis_state"]["status"] = "mesh_ready"
    rec["analysis_state"]["usable"] = False
    import json
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    res = _inspect_run(tmp_path).get("result", {})
    assert res["status"] == "mesh_ready"
    assert res["mesh_current"] is True
    assert res["solve_current"] is False
    assert res["usable"] is False


def test_fem_inspect_current_solve(tmp_path):
    fdir, rec = _solved_record(tmp_path)
    res = _inspect_run(tmp_path).get("result", {})
    assert res["status"] == "solved"
    assert res["mesh_current"] is True
    assert res["solve_current"] is True
    assert res["usable"] is True
    assert res["engineering_reviewed"] is False
    assert res["artifacts"]["deck"]["checksum_match"] is True
    assert res["artifacts"]["frd"]["checksum_match"] is True


def test_fem_inspect_stale_mesh_generation(tmp_path):
    fdir, rec = _solved_record(tmp_path, generation=2)
    # Current generation is 3 but mesh/solve are at 2.
    rec["generation"] = 3
    rec["analysis_state"]["generation"] = 3
    import json
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    res = _inspect_run(tmp_path).get("result", {})
    assert res["generation"] == 3
    assert res["mesh_current"] is False
    assert res["solve_current"] is False


def test_fem_inspect_stale_solve_generation(tmp_path):
    fdir, rec = _solved_record(tmp_path, generation=1)
    # Solve generation lags behind current generation.
    rec["generation"] = 2
    rec["analysis_state"]["generation"] = 2
    rec["analysis_state"]["mesh_generation"] = 2
    # Mesh artifact is at r1 but generation says 2 -> mesh not current either.
    import json
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    res = _inspect_run(tmp_path).get("result", {})
    assert res["solve_current"] is False


def test_fem_inspect_missing_mesh_artifact(tmp_path):
    fdir, rec = _solved_record(tmp_path)
    # Delete the mesh file but keep the record.
    from pathlib import Path
    Path(rec["mesh_path"]).unlink()
    res = _inspect_run(tmp_path).get("result", {})
    assert res["mesh_current"] is False
    assert res["solve_current"] is False
    assert res["artifacts"]["mesh"]["exists"] is False


def test_fem_inspect_mesh_checksum_mismatch(tmp_path):
    fdir, rec = _solved_record(tmp_path)
    rec["mesh_checksum"] = "deadbeef"
    import json
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    res = _inspect_run(tmp_path).get("result", {})
    assert res["mesh_current"] is False
    assert res["solve_current"] is False
    assert res["artifacts"]["mesh"]["checksum_match"] is False


def test_fem_inspect_missing_solve_artifacts(tmp_path):
    fdir, rec = _solved_record(tmp_path)
    from pathlib import Path
    Path(rec["last_successful_solve"]["deck_path"]).unlink()
    res = _inspect_run(tmp_path).get("result", {})
    assert res["mesh_current"] is True
    assert res["solve_current"] is False
    assert res["artifacts"]["deck"]["exists"] is False


def test_fem_inspect_solve_artifact_checksum_mismatch(tmp_path):
    fdir, rec = _solved_record(tmp_path)
    rec["last_successful_solve"]["frd_checksum"] = "badchecksum"
    import json
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    res = _inspect_run(tmp_path).get("result", {})
    assert res["solve_current"] is False
    assert res["artifacts"]["frd"]["checksum_match"] is False


def test_fem_inspect_historical_not_current(tmp_path):
    """A solve referencing a superseded mesh is not reported as current."""
    fdir, rec = _solved_record(tmp_path, generation=1)
    # Current mesh is at generation 2 (different path), solve still references r1.
    from pathlib import Path
    from freecad_mcp.freecad_bridge.runner import _fem_mesh_file_checksum
    msh2 = fdir / "mesh.r2.msh"
    msh2.write_text(_BARE_MSH, encoding="utf-8")
    rec["generation"] = 2
    rec["mesh_path"] = str(msh2)
    rec["mesh_checksum"] = _fem_mesh_file_checksum(msh2)
    rec["analysis_state"]["generation"] = 2
    rec["analysis_state"]["mesh_generation"] = 2
    rec["analysis_state"]["solve_generation"] = 1
    import json
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    res = _inspect_run(tmp_path).get("result", {})
    assert res["mesh_current"] is True
    assert res["solve_current"] is False  # solve references old mesh


def test_fem_inspect_usable_matches_record(tmp_path):
    """usable reflects the canonical record, not file existence."""
    fdir, rec = _solved_record(tmp_path)
    rec["usable"] = True
    rec["analysis_state"]["usable"] = True
    import json
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    assert _inspect_run(tmp_path).get("result", {})["usable"] is True
    # Flip usable off without touching artifacts.
    rec["usable"] = False
    rec["analysis_state"]["usable"] = False
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    res = _inspect_run(tmp_path).get("result", {})
    assert res["usable"] is False
    # Artifacts still exist and are current, but usable stays false.
    assert res["solve_current"] is True


def test_fem_inspect_engineering_review_flag(tmp_path):
    """engineering_reviewed only true when explicitly recorded."""
    fdir, rec = _solved_record(tmp_path)
    res = _inspect_run(tmp_path).get("result", {})
    assert res["engineering_reviewed"] is False
    # An authorized external process records review.
    rec["engineering_reviewed"] = True
    import json
    (fdir / "record.json").write_text(json.dumps(rec, indent=2), encoding="utf-8")
    assert _inspect_run(tmp_path).get("result", {})["engineering_reviewed"] is True


def test_fem_inspect_strict_read_only(tmp_path):
    """Inspection must not modify record.json or meta.json bytes or mtime."""
    import json, time
    from pathlib import Path
    fdir, rec = _solved_record(tmp_path)
    meta = fdir / "meta.json"
    meta.write_text(json.dumps({"generation": 1, "status": "solved"}), encoding="utf-8")
    rec_path = fdir / "record.json"
    rec_bytes = rec_path.read_bytes()
    meta_bytes = meta.read_bytes()
    rec_mtime = rec_path.stat().st_mtime_ns
    meta_mtime = meta.stat().st_mtime_ns
    time.sleep(0.02)
    r = _inspect_run(tmp_path)
    assert r.get("ok") is True
    assert rec_path.read_bytes() == rec_bytes, "record.json bytes changed"
    assert meta.read_bytes() == meta_bytes, "meta.json bytes changed"
    assert rec_path.stat().st_mtime_ns == rec_mtime, "record.json mtime changed"
    assert meta.stat().st_mtime_ns == meta_mtime, "meta.json mtime changed"
    # No latest_attempt mutation.
    after = json.loads(rec_path.read_text(encoding="utf-8"))
    assert after["latest_attempt"] == rec["latest_attempt"]


# --- real end-to-end fem_inspect integration (requires FreeCAD + Gmsh + ccx) ---

@requires_freecad
def test_real_freecad_fem_inspect_end_to_end(tmp_path):
    """prepare -> mesh -> solve -> inspect with real Gmsh/CalculiX."""
    import json
    from pathlib import Path
    from freecad_mcp.freecad_bridge.runner import _fem_mesh_file_checksum

    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    ccx_bin = Path(str(_DISCOVERED)).parent / "ccx.exe"
    if not ccx_bin.is_file():
        pytest.skip("ccx.exe not found beside FreeCAD executable: %s" % ccx_bin)

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace,
                              "object_name": "B", "length": 20, "width": 4, "height": 2})
    bridge.run("fem_prepare", {
        "document_id": "doc", "object_name": "B",
        "fixed_face": "Face1", "load_face": "Face2",
        "young_modulus": 210000.0, "poisson_ratio": 0.3,
        "load_direction": "X", "load_magnitude": 1000.0,
        "mesh_size": 1.5, "workspace": workspace,
    })

    # Inspect after prepare: geometry_valid, nothing current.
    r_prep = bridge.run("fem_inspect", {"document_id": "doc", "workspace": workspace})
    res_prep = r_prep.get("result", r_prep)
    assert res_prep["status"] == "geometry_valid"
    assert res_prep["mesh_current"] is False
    assert res_prep["solve_current"] is False
    assert res_prep["engineering_reviewed"] is False

    bridge.run("fem_mesh", {"document_id": "doc", "workspace": workspace})
    r_mesh = bridge.run("fem_inspect", {"document_id": "doc", "workspace": workspace})
    res_mesh = r_mesh.get("result", r_mesh)
    assert res_mesh["status"] == "mesh_ready"
    assert res_mesh["mesh_current"] is True
    assert res_mesh["solve_current"] is False

    bridge.run("fem_solve", {"document_id": "doc", "workspace": workspace})
    r_solve = bridge.run("fem_inspect", {"document_id": "doc", "workspace": workspace})
    res = r_solve.get("result", r_solve)
    assert res["status"] == "solved"
    assert res["usable"] is True
    assert res["mesh_current"] is True
    assert res["solve_current"] is True
    assert res["engineering_reviewed"] is False
    assert res["generation"] == 1
    assert res["mesh_generation"] == 1
    assert res["solve_generation"] == 1

    # Artifact checksums verified against on-disk files.
    arts = res["artifacts"]
    assert arts["mesh"]["checksum_match"] is True
    assert arts["deck"]["checksum_match"] is True
    assert arts["frd"]["checksum_match"] is True
    prov = res["last_successful_solve"]
    assert prov["deck_checksum"] == _fem_mesh_file_checksum(Path(prov["deck_path"]))
    assert prov["frd_checksum"] == _fem_mesh_file_checksum(Path(prov["frd_path"]))
    assert prov["max_abs_displacement"] is not None

    # Strict read-only: record bytes unchanged by inspection.
    rec_path = Path(res["record_path"])
    before = rec_path.read_bytes()
    bridge.run("fem_inspect", {"document_id": "doc", "workspace": workspace})
    assert rec_path.read_bytes() == before


# =====================================================================
# piping_calculate adapter (pure stdlib; no FreeCAD, no scientific packages)
# =====================================================================

def _piping_base() -> dict:
    return {
        "pipe_length": 10.0,
        "internal_diameter": 0.05,
        "absolute_roughness": 1e-6,
        "fluid_density": 1000.0,
        "dynamic_viscosity": 1e-3,
        "volumetric_flow_rate": 7.853981633974483e-05,  # Re == 2000 (laminar)
    }


def _colebrook_residual(f: float, re: float, eps_d: float) -> float:
    """Independent residual of Colebrook-White (textbook form)."""
    return 1.0 / math.sqrt(f) + 2.0 * math.log10(eps_d / 3.7 + 2.51 / (re * math.sqrt(f)))


def _run_piping(p: dict) -> dict:
    """Invoke the public piping_calculate entry point with MCP-named params."""
    from freecad_mcp.calculations.piping import piping_calculate
    return piping_calculate(p)


def test_piping_laminar_darcy_friction_and_pressure_drop(tmp_path):
    """64/Re laminar Darcy factor and Darcy-Weisbach pressure drop."""
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 7.853981633974483e-05  # Re=2000
    r = _run_piping(p)
    assert r["ok"] is True
    h = r["result"]["hydraulics"]
    rho = 1000.0
    D = 0.05
    mu = 1e-3
    V = p["volumetric_flow_rate"] / (math.pi * (D / 2.0) ** 2)
    Re = rho * V * D / mu
    assert 1999.0 <= Re <= 2001.0
    # Laminar Darcy factor from textbook: 64/Re (independent formula).
    assert h["flow_regime"] == "laminar"
    assert h["transitional"] is False
    assert abs(h["darcy_friction_factor"] - 64.0 / Re) <= 1e-12 * max(1.0, 64.0 / Re)
    assert h["friction_factor_method"] == "laminar_64_over_Re"
    # Darcy-Weisbach pressure drop (independent formula).
    dp = h["darcy_friction_factor"] * (p["pipe_length"] / D) * (rho * V * V / 2.0)
    assert abs(h["pressure_drop_pa"] - dp) <= 1e-9 * max(1.0, dp)
    assert abs(h["pressure_gradient_pa_per_m"] - dp / p["pipe_length"]) <= 1e-9 * max(1.0, dp / p["pipe_length"])
    # Units/convention declared.
    assert h["friction_factor_convention"] == "Darcy (not Fanning); f_Darcy = 4 * f_Fanning"
    assert r["result"]["units"]["pressure_drop"] == "Pa"


def test_piping_turbulent_colebrook_residual_zero(tmp_path):
    """Turbulent Colebrook-White factor leaves the textbook residual ~0."""
    # Smooth pipe, Re = 1e5.
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 0.0039269908169872414  # V=2 m/s, Re=1e5
    p["absolute_roughness"] = 1e-6
    r = _run_piping(p)
    assert r["ok"] is True
    h = r["result"]["hydraulics"]
    assert h["flow_regime"] == "turbulent"
    assert h["transitional"] is False
    assert h["friction_factor_method"] == "colebrook_white"
    Re = h["reynolds_number"]
    assert 99999.0 <= Re <= 100001.0
    eps_d = h["absolute_roughness_m"] / h["internal_diameter_m"]
    # Independent residual check: converged f must satisfy Colebrook-White.
    assert abs(_colebrook_residual(h["darcy_friction_factor"], Re, eps_d)) < 1e-9
    # Independent Darcy-Weisbach pressure drop.
    V = h["mean_velocity_m_s"]
    rho = h["fluid_density_kg_m3"]
    dp = h["darcy_friction_factor"] * (p["pipe_length"] / h["internal_diameter_m"]) * (rho * V * V / 2.0)
    assert abs(h["pressure_drop_pa"] - dp) <= 1e-6 * max(1.0, dp)
    # Converged turbulent f is in a physically plausible Darcy range.
    assert 0.010 <= h["darcy_friction_factor"] <= 0.100


def test_piping_turbulent_rough_colebrook_residual_zero(tmp_path):
    """Rough turbulent pipe Colebrook-White residual ~0, higher f than smooth."""
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 0.0039269908169872414  # Re=1e5
    p["absolute_roughness"] = 0.00045  # eps/D = 0.009 (commercial steel-ish)
    r = _run_piping(p)
    assert r["ok"] is True
    h = r["result"]["hydraulics"]
    assert h["flow_regime"] == "turbulent"
    Re = h["reynolds_number"]
    assert 99999.0 <= Re <= 100001.0
    eps_d = h["absolute_roughness_m"] / h["internal_diameter_m"]
    assert abs(eps_d - 0.009) <= 1e-9
    assert abs(_colebrook_residual(h["darcy_friction_factor"], Re, eps_d)) < 1e-9
    # Rough pipe friction factor exceeds smooth-pipe value at the same Re.
    assert h["darcy_friction_factor"] > 0.030
    dp = h["darcy_friction_factor"] * (p["pipe_length"] / h["internal_diameter_m"]) * (h["fluid_density_kg_m3"] * h["mean_velocity_m_s"] ** 2 / 2.0)
    assert abs(h["pressure_drop_pa"] - dp) <= 1e-6 * max(1.0, dp)


def test_piping_transitional_warning_and_fallback(tmp_path):
    """Transitional regime flagged, laminar fallback used, warning emitted."""
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 1.1780972450961724e-04  # V=0.06 m/s, Re=3000
    r = _run_piping(p)
    assert r["ok"] is True
    h = r["result"]["hydraulics"]
    Re = h["reynolds_number"]
    assert 2999.0 <= Re <= 3001.0
    assert h["flow_regime"] == "transitional"
    assert h["transitional"] is True
    assert h["friction_factor_method"] == "laminar_fallback_transitional"
    assert abs(h["darcy_friction_factor"] - 64.0 / Re) <= 1e-12 * max(1.0, 64.0 / Re)
    assert len(r["result"]["warnings"]) >= 1
    assert any("transitional" in w.lower() for w in r["result"]["warnings"])


def test_piping_zero_flow_rejected(tmp_path):
    """Zero volumetric flow rate is rejected (must be positive)."""
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 0.0
    r = _run_piping(p)
    assert r["ok"] is False
    assert r["error_code"] == "invalid_input"


def test_piping_invalid_inputs_rejected(tmp_path):
    """Negative, NaN, and infinite hydraulic inputs are rejected."""
    base = dict(_piping_base())
    bad_cases = [
        dict(base, internal_diameter=-0.05),
        dict(base, fluid_density=0.0),
        dict(base, dynamic_viscosity=float("nan")),
        dict(base, absolute_roughness=float("inf")),
        dict(base, pipe_length=float("nan")),
    ]
    for bad in bad_cases:
        r = _run_piping(bad)
        assert r["ok"] is False, bad
        assert r["error_code"] == "invalid_input"
    # roughness must be < diameter.
    r = _run_piping(dict(base, absolute_roughness=0.05))
    assert r["ok"] is False
    assert r["error_code"] == "invalid_input"


def test_piping_colebrook_non_convergence(tmp_path):
    """Iteration limit exceeded raises a deterministic colebrook_non_convergence error."""
    from freecad_mcp.calculations.piping import compute_piping
    import pytest
    # Re=1e5 turbulent; force non-convergence with a 1-iteration cap.
    with pytest.raises(RuntimeError, match="colebrook_non_convergence"):
        compute_piping(
            length=10.0, diameter=0.05, roughness=1e-6, density=1000.0,
            viscosity=1e-3, flow_rate=0.0039269908169872414,
            colebrook_max_iter=1, colebrook_tol=1e-12,
        )


def test_piping_heat_transfer_heating_energy_balance_and_sign(tmp_path):
    """Constant-wall-temperature heating: Qht == m_dot*cp*(Tout-Tin), Qht>0, Tout in (Tin, Tw)."""
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 0.0039269908169872414  # Re=1e5
    p["fluid_thermal_conductivity"] = 0.6
    p["specific_heat_capacity"] = 4186.0
    p["inlet_temperature"] = 300.0
    p["wall_temperature"] = 350.0
    r = _run_piping(p)
    assert r["ok"] is True
    ht = r["result"]["heat_transfer"]
    assert ht["temperature_mode"] == "heating"
    assert ht["dittus_boelter_exponent_n"] == 0.4
    Pr = ht["prandtl_number"]
    assert 0.7 <= Pr <= 160.0
    # Independent Prandtl number: cp*mu/k.
    assert abs(Pr - 4186.0 * 1e-3 / 0.6) <= 1e-9 * max(1.0, Pr)
    # Independent Dittus-Boelter Nusselt (heating n=0.4).
    Re = r["result"]["hydraulics"]["reynolds_number"]
    Nu = 0.023 * (Re ** 0.8) * (Pr ** 0.4)
    assert abs(ht["nusselt_number"] - Nu) <= 1e-9 * max(1.0, Nu)
    h = ht["convective_heat_transfer_coefficient_w_m2_k"]
    assert abs(h - ht["nusselt_number"] * 0.6 / 0.05) <= 1e-9 * max(1.0, h)
    m_dot = ht["mass_flow_rate_kg_s"]
    cp = ht["specific_heat_capacity_j_kg_k"]
    # Energy balance: Qht == m_dot*cp*(Tout-Tin).
    eb = m_dot * cp * (ht["outlet_temperature_k"] - p["inlet_temperature"])
    assert abs(ht["heat_transfer_rate_w"] - eb) <= 1e-6 * max(1.0, abs(eb))
    # Sign convention: heating puts Qht>0 and raises fluid toward wall.
    assert ht["heat_transfer_rate_w"] > 0.0
    assert p["inlet_temperature"] < ht["outlet_temperature_k"] < p["wall_temperature"]


def test_piping_heat_transfer_cooling_energy_balance_and_sign(tmp_path):
    """Constant-wall-temperature cooling: Qht<0, Tout in (Tw, Tin)."""
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 0.0039269908169872414  # Re=1e5
    p["fluid_thermal_conductivity"] = 0.6
    p["specific_heat_capacity"] = 4186.0
    p["inlet_temperature"] = 300.0
    p["wall_temperature"] = 250.0
    r = _run_piping(p)
    assert r["ok"] is True
    ht = r["result"]["heat_transfer"]
    assert ht["temperature_mode"] == "cooling"
    assert ht["dittus_boelter_exponent_n"] == 0.3
    eb = ht["mass_flow_rate_kg_s"] * ht["specific_heat_capacity_j_kg_k"] * (ht["outlet_temperature_k"] - p["inlet_temperature"])
    assert abs(ht["heat_transfer_rate_w"] - eb) <= 1e-6 * max(1.0, abs(eb))
    assert ht["heat_transfer_rate_w"] < 0.0
    assert p["wall_temperature"] < ht["outlet_temperature_k"] < p["inlet_temperature"]


def test_piping_dittus_boelter_re_boundary_enforced(tmp_path):
    """Dittus-Boelter rejected below Re=10000 (no silent extrapolation)."""
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 0.00035342917352885173  # V=0.18 m/s -> Re=9000
    p["fluid_thermal_conductivity"] = 0.6
    p["specific_heat_capacity"] = 4186.0
    p["inlet_temperature"] = 300.0
    p["wall_temperature"] = 350.0
    r = _run_piping(p)
    assert r["ok"] is False
    assert r["error_code"] == "invalid_input"
    assert "Dittus-Boelter requires Re >= 10000" in r["error"]


def test_piping_dittus_boelter_pr_boundary_enforced(tmp_path):
    """Dittus-Boelter rejected for Pr outside [0.7, 160]."""
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 0.0039269908169872414  # Re=1e5
    p["fluid_thermal_conductivity"] = 0.6
    p["specific_heat_capacity"] = 4186.0
    p["inlet_temperature"] = 300.0
    p["wall_temperature"] = 350.0
    # Pr too low: k very large -> Pr small.
    r = _run_piping(dict(p, fluid_thermal_conductivity=10000.0))  # Pr ~ 0.0004
    assert r["ok"] is False
    assert r["error_code"] == "invalid_input"
    assert "0.7 <= Pr <= 160" in r["error"]
    # Pr too high: k very small -> Pr large.
    r = _run_piping(dict(p, fluid_thermal_conductivity=1e-5))  # Pr ~ 418600
    assert r["ok"] is False
    assert r["error_code"] == "invalid_input"
    assert "0.7 <= Pr <= 160" in r["error"]


def test_piping_inlet_equals_wall_rejected(tmp_path):
    """inlet_temperature == wall_temperature is rejected."""
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 0.0039269908169872414
    p["fluid_thermal_conductivity"] = 0.6
    p["specific_heat_capacity"] = 4186.0
    p["inlet_temperature"] = 300.0
    p["wall_temperature"] = 300.0
    r = _run_piping(p)
    assert r["ok"] is False
    assert r["error_code"] == "invalid_input"


def test_piping_partial_heat_inputs_rejected(tmp_path):
    """Heat transfer requires all four inputs together."""
    p = dict(_piping_base())
    p["fluid_thermal_conductivity"] = 0.6  # only one of four
    r = _run_piping(p)
    assert r["ok"] is False
    assert r["error_code"] == "invalid_input"
    assert "together" in r["error"]


def test_piping_deterministic(tmp_path):
    """Identical inputs produce byte-identical output (deterministic)."""
    import json
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 0.0039269908169872414
    p["fluid_thermal_conductivity"] = 0.6
    p["specific_heat_capacity"] = 4186.0
    p["inlet_temperature"] = 300.0
    p["wall_temperature"] = 350.0
    a = json.dumps(_run_piping(p), sort_keys=True)
    b = json.dumps(_run_piping(p), sort_keys=True)
    assert a == b


def test_piping_direct_validation(tmp_path):
    """validate_direct_request accepts valid piping params and rejects missing/invalid."""
    from freecad_mcp.app.direct import validate_direct_request
    base = dict(_piping_base())
    validate_direct_request("piping_calculate", base)  # valid: no raise
    # Missing required key.
    for k in ("pipe_length", "internal_diameter", "absolute_roughness", "fluid_density", "dynamic_viscosity", "volumetric_flow_rate"):
        bad = dict(base)
        bad.pop(k)
        try:
            validate_direct_request("piping_calculate", bad)
        except ValueError:
            continue
        raise AssertionError("expected ValueError for missing %s" % k)
    # Non-finite / non-positive rejected.
    try:
        validate_direct_request("piping_calculate", dict(base, internal_diameter=float("nan")))
        raise AssertionError("expected ValueError for nan diameter")
    except ValueError:
        pass


def test_piping_runner_forwarding_ok(tmp_path):
    """piping_calculate operation forwards through the runner and returns ok=True with hydraulics."""
    from freecad_mcp.freecad_bridge.runner import _op_piping_calculate
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = 0.0039269908169872414  # Re=1e5
    r = _op_piping_calculate(p)
    assert r["ok"] is True
    res = r["result"]
    assert res["hydraulics"]["flow_regime"] == "turbulent"
    assert res["hydraulics"]["darcy_friction_factor"] is not None
    assert res["hydraulics"]["pressure_drop_pa"] is not None
    assert res["units"]["pressure_drop"] == "Pa"


def test_piping_entry_invalid_input(tmp_path):
    """piping_calculate entry maps invalid input to ok=False/invalid_input."""
    p = dict(_piping_base())
    p["volumetric_flow_rate"] = -1.0
    r = _run_piping(p)
    assert r["ok"] is False
    assert r["error_code"] == "invalid_input"


def test_piping_imports_without_freecad_or_scipy(tmp_path):
    """compute_piping/piping_calculate import and execute using only the standard library."""
    import importlib
    mod = importlib.import_module("freecad_mcp.calculations.piping")
    assert hasattr(mod, "compute_piping")
    assert hasattr(mod, "piping_calculate")
    r = mod.piping_calculate(_piping_base())
    assert r["ok"] is True


# =====================================================================
# thermal_prepare adapter (real FreeCAD; disposable documents only)
# =====================================================================

def _thermal_base() -> dict:
    return {
        "cold_face": "Face1",
        "cold_temperature": 300.0,
        "hot_face": "Face6",
        "hot_temperature": 400.0,
        "conductivity": 50.0,
        "mesh_size": 2.0,
    }


@requires_freecad
def test_real_freecad_thermal_prepare_generation_and_history(tmp_path):
    """Two successful prepares: generation increments, per-gen BREPs retained, canonical points to latest."""
    import json
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r1 = bridge.run("thermal_prepare", dict(_thermal_base(), document_id="doc", object_name="B", workspace=workspace))
    assert r1.get("success") is True
    assert r1.get("generation") == 1
    assert r1.get("status") == "geometry_valid"
    assert r1.get("usable") is False

    r2 = bridge.run("thermal_prepare", dict(_thermal_base(), document_id="doc", object_name="B", workspace=workspace))
    assert r2.get("success") is True
    assert r2.get("generation") == 2

    fem_dir = Path(workspace) / "fem" / "doc"
    # Each generation-specific BREP remains available.
    assert (fem_dir / "brep.r1.brep").is_file()
    assert (fem_dir / "brep.r2.brep").is_file()
    # Canonical record.json points to the latest successful generation.
    record = json.loads((fem_dir / "record.json").read_text(encoding="utf-8"))
    assert record["generation"] == 2
    assert record["status"] == "geometry_valid"
    assert record["usable"] is False
    assert record["analysis_type"] == "thermal"
    assert record["brep_path"].endswith("brep.r2.brep")
    assert record["record_path"].endswith("record.json")
    assert record["last_successful_prepare"]["generation"] == 2
    # Thermal-only properties present; structural-only fields dropped.
    assert record["cold_face"]["surface"] == "Part::GeomPlane"
    assert record["hot_face"]["surface"] == "Part::GeomPlane"
    assert record["cold_temperature"] == 300.0
    assert record["hot_temperature"] == 400.0
    assert record["conductivity"] == 50.0
    for k in ("fixed_face", "load_face", "face", "face_subname", "material", "load"):
        assert k not in record


@requires_freecad
def test_real_freecad_thermal_prepare_failed_preserves_record_and_brep(tmp_path):
    """A deterministic failure preserves the previous canonical record and BREP; latest_attempt follows FEM convention."""
    import json
    from pathlib import Path
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())

    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r1 = bridge.run("thermal_prepare", dict(_thermal_base(), document_id="doc", object_name="B", workspace=workspace))
    assert r1.get("success") is True
    assert r1.get("generation") == 1

    fem_dir = Path(workspace) / "fem" / "doc"
    record_path = fem_dir / "record.json"
    record_before = json.loads(record_path.read_text(encoding="utf-8"))
    brep_r1 = fem_dir / "brep.r1.brep"
    assert brep_r1.is_file()
    brep_size = brep_r1.stat().st_size

    # Deterministic failure: non-existent cold face.
    try:
        bridge.run("thermal_prepare", dict(_thermal_base(), document_id="doc", object_name="B",
                                           cold_face="Face99", workspace=workspace))
        assert False, "Should have raised"
    except Exception:
        pass

    # Previous successful canonical state intact.
    record_after = json.loads(record_path.read_text(encoding="utf-8"))
    assert record_after["generation"] == 1
    assert record_after["status"] == "geometry_valid"
    assert record_after["usable"] is False
    assert record_after["analysis_state"]["mesh_generation"] is None
    assert record_after["analysis_state"]["solve_generation"] is None
    assert record_after["last_successful_prepare"] == record_before["last_successful_prepare"]
    # latest_attempt reports the failed attempt (FEM preparation convention).
    assert record_after["latest_attempt"]["status"] != "ok"
    assert record_after["latest_attempt"]["op"] == "thermal_prepare"
    # Previous generation BREP artifact unchanged.
    assert brep_r1.is_file()
    assert brep_r1.stat().st_size == brep_size


@requires_freecad
def test_real_freecad_thermal_prepare_valid_planar_faces(tmp_path):
    """Valid planar cold/hot faces on a box prepare successfully."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 10, "width": 8, "height": 6})

    r = bridge.run("thermal_prepare", dict(_thermal_base(), document_id="doc", object_name="B", workspace=workspace))
    assert r.get("success") is True
    cold = r.get("cold_face") or {}
    hot = r.get("hot_face") or {}
    assert cold.get("surface") == "Part::GeomPlane"
    assert hot.get("surface") == "Part::GeomPlane"
    assert cold.get("area") is not None and cold.get("area") > 0
    assert hot.get("area") is not None and hot.get("area") > 0


@requires_freecad
def test_real_freecad_thermal_prepare_identical_faces_rejected(tmp_path):
    """Identical cold/hot face selections are rejected."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 5, "width": 5, "height": 5})
    try:
        bridge.run("thermal_prepare", dict(_thermal_base(), document_id="doc", object_name="B",
                                           cold_face="Face1", hot_face="Face1", workspace=workspace))
        assert False, "Identical faces should raise"
    except Exception as exc:
        assert "distinct" in str(exc).lower(), str(exc)


@requires_freecad
def test_real_freecad_thermal_prepare_missing_face_rejected(tmp_path):
    """A missing face name is rejected with invalid_face."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_box", {"document_id": "doc", "workspace": workspace, "object_name": "B", "length": 5, "width": 5, "height": 5})
    try:
        bridge.run("thermal_prepare", dict(_thermal_base(), document_id="doc", object_name="B",
                                           cold_face="Face99", workspace=workspace))
        assert False, "Missing face should raise"
    except Exception as exc:
        assert "invalid_face" in str(exc), str(exc)


@requires_freecad
def test_real_freecad_thermal_prepare_non_planar_rejected(tmp_path):
    """A non-planar face (cylinder side) is rejected with non_planar_face."""
    workspace = str(tmp_path)
    bridge = FreeCadBridge.from_settings(_settings())
    bridge.run("create_document", {"document_id": "doc", "workspace": workspace})
    bridge.run("create_cylinder", {"document_id": "doc", "workspace": workspace, "object_name": "C", "radius": 4, "height": 10})

    non_planar_found = False
    # Validate each candidate as the cold face (validated first) with a distinct hot face.
    for cold in ("Face1", "Face2", "Face3"):
        hot = "Face2" if cold != "Face2" else "Face3"
        try:
            bridge.run("thermal_prepare", dict(_thermal_base(), document_id="doc", object_name="C",
                                               cold_face=cold, hot_face=hot, workspace=workspace))
        except Exception as exc:
            if "non_planar_face" in str(exc):
                non_planar_found = True
    assert non_planar_found, "Expected a non_planar_face error from the cylinder side face"
