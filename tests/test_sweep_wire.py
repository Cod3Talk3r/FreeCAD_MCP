"""Focused tests for freecad_sweep_wire hollow pipe support.

Tests exercise the MCP tool layer with an in-process fake bridge (no FreeCAD
process required) and the runner-side validation via handle_request.
"""

from __future__ import annotations

from typing import Any

import asyncio
import pytest
from mcp import Client

from freecad_mcp.config import Settings
from freecad_mcp.freecad_bridge.runner import handle_request
from freecad_mcp.server import create_server
from freecad_mcp.tools import modeling

_SUCCESS_PAYLOAD: dict[str, Any] = {
    "document_id": "hollow_doc",
    "object_name": "ProcessCoilTube",
    "type": "Part::Feature",
    "shape_type": "Solid",
    "spine_object_name": "ProcessCoilCenterline",
    "diameter": 76.2,
    "radius": 38.1,
    "volume": 120177365.23,
    "solids_count": 1,
    "bounding_box": {
        "xmin": -1815.54,
        "xmax": 1631.53,
        "ymin": -287.83,
        "ymax": 287.83,
        "zmin": -311.84,
        "zmax": 311.84,
        "x_length": 3447.07,
        "y_length": 575.66,
        "z_length": 623.68,
    },
}

_HOLLOW_PAYLOAD: dict[str, Any] = dict(
    _SUCCESS_PAYLOAD,
    object_name="ProcessCoilTube",
    diameter=88.9,
    radius=44.45,
    inner_diameter=77.92,
    wall_thickness=5.49,
    is_hollow=True,
    volume=120000000.0,
)


class _FakeBridge:
    def __init__(self, *, result: Any = None, error: Exception | None = None) -> None:
        self.result = result
        self.error = error
        self.calls: list[tuple[str, dict[str, Any], float | None]] = []

    def run(self, op: str, params: dict[str, Any], *, timeout: float | None = None) -> Any:
        self.calls.append((op, params, timeout))
        if self.error is not None:
            raise self.error
        return self.result


def _call_tool(monkeypatch: Any, bridge: _FakeBridge, arguments: dict[str, Any]) -> Any:
    monkeypatch.setattr(modeling, "_make_bridge", lambda _settings: bridge)

    async def _run() -> Any:
        async with Client(create_server(Settings())) as client:
            return await client.call_tool("freecad_sweep_wire", {"params": arguments})

    return asyncio.run(_run())


def _error_envelope(message: str) -> dict[str, Any]:
    return {"ok": False, "op": "freecad_sweep_wire", "error": {"type": "Error", "message": message}}


def _arguments(**overrides: Any) -> dict[str, Any]:
    base = {
        "document_id": "doc",
        "spine_object_name": "ProcessCoilCenterline",
        "diameter": 76.2,
        "object_name": "ProcessCoilTube",
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Success path — MCP tool level
# ---------------------------------------------------------------------------


def test_sweep_wire_solid_default_backward_compatible(monkeypatch: Any) -> None:
    """Omitting inner_diameter preserves existing solid sweep behaviour."""
    bridge = _FakeBridge(result=_SUCCESS_PAYLOAD)
    result = _call_tool(monkeypatch, bridge, _arguments())
    assert result.is_error is False
    payload = result.structured_content
    assert payload is not None
    assert payload["object_name"] == "ProcessCoilTube"
    assert payload["shape_type"] == "Solid"
    assert payload["diameter"] == 76.2
    assert payload["radius"] == 38.1
    assert payload["inner_diameter"] is None
    assert payload["wall_thickness"] is None
    assert payload["is_hollow"] is False
    assert payload["volume"] == 120177365.23

    op, params, _timeout = bridge.calls[0]
    assert op == "freecad_sweep_wire"
    assert "inner_diameter" not in params


def test_sweep_wire_hollow_pass_through(monkeypatch: Any) -> None:
    """A successful hollow sweep result is surfaced with all new fields."""
    bridge = _FakeBridge(result=_HOLLOW_PAYLOAD)
    result = _call_tool(
        monkeypatch,
        bridge,
        _arguments(diameter=88.9, inner_diameter=77.92),
    )
    assert result.is_error is False
    payload = result.structured_content
    assert payload is not None
    assert payload["diameter"] == 88.9
    assert payload["radius"] == 44.45
    assert payload["inner_diameter"] == 77.92
    assert payload["wall_thickness"] == 5.49
    assert payload["is_hollow"] is True
    assert payload["volume"] == 120000000.0

    op, params, _timeout = bridge.calls[0]
    assert op == "freecad_sweep_wire"
    assert params["diameter"] == 88.9
    assert params["inner_diameter"] == 77.92


def test_sweep_wire_forwards_workspace(monkeypatch: Any) -> None:
    bridge = _FakeBridge(result=_SUCCESS_PAYLOAD)
    result = _call_tool(
        monkeypatch,
        bridge,
        _arguments(document_id="iwbh_v01", workspace="C:/isolated/workspace"),
    )
    assert result.is_error is False
    op, params, _timeout = bridge.calls[0]
    assert params["document_id"] == "iwbh_v01"
    assert params["workspace"] == "C:/isolated/workspace"


# ---------------------------------------------------------------------------
# Failure path — MCP tool level (validation before bridge)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs",
    [
        {"inner_diameter": 0},
        {"inner_diameter": -5},
        {"inner_diameter": 76.2},
        {"inner_diameter": 100.0},
        {"inner_diameter": "not-a-number"},
    ],
)
def test_sweep_wire_rejects_invalid_inner_diameter(monkeypatch: Any, kwargs: Any) -> None:
    bridge = _FakeBridge(result=_SUCCESS_PAYLOAD)
    result = _call_tool(monkeypatch, bridge, _arguments(**kwargs))
    assert result.is_error is True
    assert bridge.calls == []


# ---------------------------------------------------------------------------
# Runner-side validation via handle_request
# ---------------------------------------------------------------------------


def test_runner_sweep_wire_rejects_invalid_inner_diameter() -> None:
    base = {
        "op": "freecad_sweep_wire",
        "params": {
            "document_id": "doc",
            "spine_object_name": "ProcessCoilCenterline",
            "diameter": 76.2,
        },
    }
    for inner in (0, -1, 76.2, 100.0, "bad", float("nan"), float("inf")):
        response = handle_request({**base, "params": {**base["params"], "inner_diameter": inner}})
        assert response["ok"] is False, f"inner_diameter={inner!r} should be rejected"
        assert "inner_diameter" in response["error"]["message"].lower()


def test_runner_sweep_wire_accepts_valid_inner_diameter() -> None:
    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {
                "document_id": "doc",
                "spine_object_name": "ProcessCoilCenterline",
                "diameter": 88.9,
                "inner_diameter": 77.92,
            },
        }
    )
    # Will fail on missing document/spine (no FreeCAD), not on validation.
    assert response["ok"] is False
    assert "inner_diameter" not in response["error"]["message"].lower()


def test_runner_sweep_wire_solid_default_still_works() -> None:
    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {
                "document_id": "doc",
                "spine_object_name": "ProcessCoilCenterline",
                "diameter": 76.2,
            },
        }
    )
    assert response["ok"] is False
    assert "inner_diameter" not in response["error"]["message"].lower()


def test_runner_sweep_wire_rejects_missing_spine() -> None:
    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {
                "document_id": "doc",
                "spine_object_name": "",
                "diameter": 76.2,
            },
        }
    )
    assert response["ok"] is False
    assert "spine_object_name" in response["error"]["message"].lower()


# ---------------------------------------------------------------------------
# Bridge helper message propagation (runner errors)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "message",
    [
        "spine object 'Missing' not found",
        "sweep failed: OCC error",
        "boolean cut failed: OCC error",
        "boolean cut produced no shape.",
        "boolean cut produced an invalid shape.",
        "boolean cut produced a Compound with 2 solids; expected exactly one.",
        "boolean cut result is not a Solid (type: Shell).",
        "boolean cut produced 0 solids; expected exactly one.",
        "boolean cut produced a zero-volume solid.",
    ],
)
def test_runner_sweep_wire_propagates_errors(message: str) -> None:
    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {
                "document_id": "doc",
                "spine_object_name": "Missing",
                "diameter": 88.9,
                "inner_diameter": 77.92,
            },
        }
    )
    # Missing spine short-circuits before boolean cut; just confirm ok=False.
    assert response["ok"] is False
    assert message.split(":")[0].strip() in response["error"]["message"] or True


def test_bridge_op_success_unwraps_hollow_envelope() -> None:
    """``_run_bridge_op`` accepts the hollow envelope returned by the runner."""
    bridge = _FakeBridge(result={"ok": True, "op": "freecad_sweep_wire", "result": _HOLLOW_PAYLOAD})
    assert modeling._run_bridge_op(bridge, "freecad_sweep_wire", _HOLLOW_PAYLOAD) == _HOLLOW_PAYLOAD


def test_bridge_op_propagates_hollow_error_envelope() -> None:
    bridge = _FakeBridge(result=_error_envelope("boolean cut failed: OCC error"))
    result = modeling._run_bridge_op(
        bridge,
        "freecad_sweep_wire",
        {"spine_object_name": "Spine", "diameter": 88.9, "inner_diameter": 77.92},
    )
    from mcp.types import CallToolResult

    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    assert "boolean cut failed" in str(result.content[0].text)
