"""Rebuild the threaded fastener benchmark through real MCP tools."""

import asyncio
import json
import os
from pathlib import Path
from time import perf_counter
from typing import Any

import pytest
from mcp import Client

from freecad_mcp.config import load_settings
from freecad_mcp.freecad_bridge import find_freecad_executable
from freecad_mcp.server import create_server


@pytest.mark.parametrize("hybrid", [False, True], ids=["direct", "hybrid"])
def test_threaded_fastener_rebuild(tmp_path: Path, hybrid: bool) -> None:
    if not find_freecad_executable():
        pytest.skip("FreeCAD console executable not found")
    if hybrid and not os.environ.get("FREECAD_MCP_TAIGA_SOURCE"):
        pytest.skip("Set FREECAD_MCP_TAIGA_SOURCE for the hybrid build")

    fixture = json.loads((Path(__file__).parent / "fixtures" / "threaded_fastener.json").read_text())
    baseline = fixture["baseline"]

    async def run() -> None:
        build_calls = workflow_steps = expert_steps = 0
        workflow_counts = dict.fromkeys(("execution_failures", "geometry_failures", "warning_steps",
                                         "no_effect_steps", "skipped_steps", "recovered_steps"), 0)
        async with Client(create_server(load_settings())) as client:
            async def call(tool: str, **params: Any) -> dict[str, Any]:
                params["workspace"] = str(tmp_path)
                if tool == "run_workflow":
                    args = params
                else:
                    args = {"params": params}
                result = await client.call_tool(tool, args)
                assert not result.is_error, (tool, result.content)
                data = result.structured_content
                assert data is not None, (tool, result.content)
                return data

            async def workflow(steps: list[dict[str, Any]]) -> dict[str, Any]:
                return await call("run_workflow", document_id="fastener", steps=steps)

            async def build_workflow(steps: list[dict[str, Any]]) -> None:
                nonlocal build_calls, workflow_steps
                result = await workflow(steps)
                assert result["ok"] and result["completed_steps"] == len(steps), result
                build_calls += 1
                workflow_steps += len(steps)
                for counter in workflow_counts:
                    workflow_counts[counter] += result[counter]

            start = perf_counter()
            await build_workflow([{"operation": "create_document"}])
            if hybrid:
                for name, goal in fixture["goals"].items():
                    source = f"source_{name}"
                    result = await call("taiga_build", document_id=source, goal=goal)
                    assert result["ok"] and result["match"], result
                    expert_steps += result["steps"]
                    inventory = await call("list_objects", document_id=source)
                    features = [o for o in inventory["objects"]
                                if o["type"] in ("PartDesign::Pad", "PartDesign::Pocket", "Part::Feature")]
                    assert features, f"No solid feature found in Taiga-built {source}"
                    solid = features[-1]
                    target_name = {"Head": "HeadPad", "Shaft": "Shaft", "DrilledNut": "DrilledNut"}[name]
                    await call("copy_shape", source_document_id=source, source_object_name=solid["name"],
                               target_document_id="fastener", target_object_name=target_name)
                    build_calls += 3
            else:
                await build_workflow(fixture["method_a"])
            await build_workflow(fixture["finish"])
            elapsed = perf_counter() - start
            assert not any(workflow_counts.values()), workflow_counts

            for name, volume in baseline["volumes_mm3"].items():
                info = await call("inspect_object", document_id="fastener", object_name=name)
                assert info["volume"] == pytest.approx(volume, rel=0, abs=baseline["volume_abs_tol_mm3"])
                shape = await call("shape_diagnostics", document_id="fastener", object_name=name)
                assert shape["is_valid"] and shape["solid_count"] == 1, shape

            reopen = await call("validate_reopen", document_id="fastener")
            assert reopen["all_passed"], reopen
            pitch = fixture["finish"][1]["parameters"]["pitch"]
            placement = fixture["finish"][-1]["parameters"]
            interference = []
            for angle in baseline["motion_angles_deg"]:
                if angle:
                    await call("set_placement", document_id="fastener", object_name="Nut",
                               x=placement["x"], y=placement["y"], z=placement["z"] + pitch * angle / 360,
                               rotation_axis=[0, 0, 1], rotation_angle_deg=angle)
                contact = await call("shape_to_shape", document_id="fastener", object_name="Bolt",
                                     second_object_name="Nut")
                assert contact["reliable"], contact
                interference.append(contact["intersection_volume_mm3"])
            assert interference == pytest.approx(baseline["interference_mm3"], rel=0,
                                                  abs=baseline["interference_abs_tol_mm3"])
            assembly_accepted = all(value <= baseline["interference_abs_tol_mm3"] for value in interference)
            assert assembly_accepted == baseline["assembly_accepted"]

            rejected = await workflow([
                {"operation": "create_box", "parameters": {"object_name": "RemoteTool", "x": 100}},
                {"operation": "boolean_cut", "parameters": {"base_object": "Bolt", "tool_object": "RemoteTool",
                 "result_name": "RejectedCut", "validation_mode": "strict"}},
            ])
            assert not rejected["ok"] and rejected["geometry_failures"] == 1, rejected
            assert rejected["steps"][1]["error"]["error_code"] == "BOOLEAN_NO_EFFECT"
            inventory = await call("list_objects", document_id="fastener")
            assert all(obj["name"] != "RejectedCut" for obj in inventory["objects"])
            print(json.dumps(dict(route="hybrid" if hybrid else "direct", build_seconds=elapsed,
                                  build_calls=build_calls, workflow_steps=workflow_steps, expert_steps=expert_steps,
                                  workflow_counts=workflow_counts, valid_parts=2, interference_mm3=interference,
                                  assembly_accepted=assembly_accepted), sort_keys=True))

    asyncio.run(run())
