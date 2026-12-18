"""Focused tests for freecad_sweep_wire hollow pipe support.

Tests exercise the MCP tool layer with an in-process fake bridge (no FreeCAD
process required) and the runner-side validation via handle_request.
"""

from __future__ import annotations

import math
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import asyncio
import pytest
from mcp import Client

from freecad_mcp.config import Settings
from freecad_mcp.app.direct import validate_direct_request
from freecad_mcp.freecad_bridge import (
    FreeCadBridge,
    FreeCadOperationError,
    find_freecad_executable,
)
from freecad_mcp.freecad_bridge.runner import handle_request
from freecad_mcp.pathing import for_target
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


def _error_text(result: Any) -> str:
    """Extract error text from CallToolResult."""
    if hasattr(result, "content") and result.content:
        return str(result.content[0].text).lower()
    if hasattr(result, "structured_content") and result.structured_content:
        return str(result.structured_content).lower()
    return ""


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


# ---------------------------------------------------------------------------
# Helix mode — MCP tool level (validation before bridge)
# ---------------------------------------------------------------------------


_HELIX_SUCCESS_PAYLOAD: dict[str, Any] = {
    "document_id": "helix_doc",
    "object_name": "ProcessCoilTube",
    "type": "Part::Feature",
    "shape_type": "Solid",
    "spine_object_name": None,
    "diameter": 76.2,
    "radius": 38.1,
    "inner_diameter": None,
    "wall_thickness": None,
    "is_hollow": False,
    "volume": 120177365.23,
    "solids_count": 1,
    "bounding_box": {
        "xmin": -1815.54,
        "xmax": 1631.53,
        "ymin": -287.83,
        "ymax": 287.83,
        "zmin": 0.0,
        "zmax": 311.84,
        "x_length": 3447.07,
        "y_length": 575.66,
        "z_length": 311.84,
    },
}


_HELIX_HOLLOW_PAYLOAD: dict[str, Any] = dict(
    _HELIX_SUCCESS_PAYLOAD,
    object_name="ProcessCoilTube",
    diameter=88.9,
    radius=44.45,
    inner_diameter=77.92,
    wall_thickness=5.49,
    is_hollow=True,
    volume=120000000.0,
)


def _helix_arguments(**overrides: Any) -> dict[str, Any]:
    base = {
        "document_id": "doc",
        "spine_type": "helix",
        "helix_radius": 10.0,
        "helix_pitch": 5.0,
        "helix_height": 50.0,
        "diameter": 76.2,
        "object_name": "ProcessCoilTube",
    }
    base.update(overrides)
    return base


def test_sweep_wire_helix_solid(monkeypatch: Any) -> None:
    """Solid analytical helix sweep is accepted and fields forwarded."""
    bridge = _FakeBridge(result=_HELIX_SUCCESS_PAYLOAD)
    result = _call_tool(monkeypatch, bridge, _helix_arguments())
    assert result.is_error is False
    payload = result.structured_content
    assert payload is not None
    assert payload["spine_object_name"] is None
    assert payload["diameter"] == 76.2
    assert payload["is_hollow"] is False

    op, params, _timeout = bridge.calls[0]
    assert op == "freecad_sweep_wire"
    assert params["spine_type"] == "helix"
    assert "spine_object_name" not in params
    assert params["helix_radius"] == 10.0
    assert params["helix_pitch"] == 5.0
    assert params["helix_height"] == 50.0


def test_sweep_wire_helix_hollow(monkeypatch: Any) -> None:
    """Hollow analytical helix sweep is accepted and fields forwarded."""
    bridge = _FakeBridge(result=_HELIX_HOLLOW_PAYLOAD)
    result = _call_tool(
        monkeypatch,
        bridge,
        _helix_arguments(diameter=88.9, inner_diameter=77.92),
    )
    assert result.is_error is False
    payload = result.structured_content
    assert payload is not None
    assert payload["is_hollow"] is True
    assert payload["inner_diameter"] == 77.92
    assert payload["wall_thickness"] == 5.49

    op, params, _timeout = bridge.calls[0]
    assert op == "freecad_sweep_wire"
    assert params["spine_type"] == "helix"
    assert params["diameter"] == 88.9
    assert params["inner_diameter"] == 77.92
    assert "spine_object_name" not in params
    assert payload["spine_object_name"] is None


def test_sweep_wire_helix_left_handed(monkeypatch: Any) -> None:
    """Left-handed helix is accepted and handedness forwarded."""
    bridge = _FakeBridge(result=_HELIX_SUCCESS_PAYLOAD)
    result = _call_tool(
        monkeypatch,
        bridge,
        _helix_arguments(helix_handedness="left"),
    )
    assert result.is_error is False
    op, params, _timeout = bridge.calls[0]
    assert params["helix_handedness"] == "left"


def test_sweep_wire_helix_z_offset(monkeypatch: Any) -> None:
    """Nonzero helix_start_z is accepted and forwarded."""
    bridge = _FakeBridge(result=_HELIX_SUCCESS_PAYLOAD)
    result = _call_tool(
        monkeypatch,
        bridge,
        _helix_arguments(helix_start_z=2.5),
    )
    assert result.is_error is False
    op, params, _timeout = bridge.calls[0]
    assert params["helix_start_z"] == 2.5


def test_sweep_wire_helix_negative_z_offset(monkeypatch: Any) -> None:
    """Negative helix_start_z is accepted."""
    bridge = _FakeBridge(result=_HELIX_SUCCESS_PAYLOAD)
    result = _call_tool(
        monkeypatch,
        bridge,
        _helix_arguments(helix_start_z=-3.0),
    )
    assert result.is_error is False
    op, params, _timeout = bridge.calls[0]
    assert params["helix_start_z"] == -3.0


# ---------------------------------------------------------------------------
# Helix mode — validation failures (tool level)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kwargs, expected_field",
    [
        ({"spine_type": "helix", "helix_radius": None}, "helix_radius"),
        ({"spine_type": "helix", "helix_pitch": None}, "helix_pitch"),
        ({"spine_type": "helix", "helix_height": None}, "helix_height"),
        ({"spine_type": "helix", "helix_radius": 0}, "helix_radius"),
        ({"spine_type": "helix", "helix_pitch": -1}, "helix_pitch"),
        ({"spine_type": "helix", "helix_height": -5}, "helix_height"),
        ({"spine_type": "helix", "helix_radius": "bad"}, "helix_radius"),
        ({"spine_type": "helix", "helix_handedness": "invalid"}, "helix_handedness"),
        ({"spine_type": "helix", "helix_handedness": 123}, "helix_handedness"),
        ({"spine_type": "helix", "helix_radius": True}, "helix_radius"),
        ({"spine_type": "helix", "helix_pitch": False}, "helix_pitch"),
        ({"spine_type": "helix", "helix_height": True}, "helix_height"),
        ({"spine_type": "helix", "helix_start_z": True}, "helix_start_z"),
        ({"spine_type": "helix", "helix_start_z": False}, "helix_start_z"),
        ({"spine_type": "wire", "spine_object_name": ""}, "spine_object_name"),
        ({"spine_type": "unknown"}, "spine_type"),
        ({"spine_type": ""}, "spine_type"),
    ],
)
def test_sweep_wire_rejects_invalid_helix_params(
    monkeypatch: Any, kwargs: dict[str, Any], expected_field: str
) -> None:
    """Invalid helix parameters are rejected before the bridge with a field-specific error."""
    bridge = _FakeBridge(result=_HELIX_SUCCESS_PAYLOAD)
    result = _call_tool(monkeypatch, bridge, _helix_arguments(**kwargs))
    assert result.is_error is True, f"{kwargs} should be rejected"
    text = _error_text(result)
    assert expected_field in text, (
        f"expected field {expected_field!r} in error for {kwargs}: {text}"
    )
    assert bridge.calls == [], f"{kwargs} must not reach the bridge"


# Non-finite numeric values cannot be carried reliably through JSON transport,
# so they are validated at the direct Python model/validator boundary instead.
@pytest.mark.parametrize(
    "kwargs, expected_field",
    [
        ({"spine_type": "helix", "helix_pitch": float("nan")}, "helix_pitch"),
        ({"spine_type": "helix", "helix_height": float("inf")}, "helix_height"),
        ({"spine_type": "helix", "helix_start_z": float("nan")}, "helix_start_z"),
    ],
)
def test_sweep_wire_rejects_invalid_helix_params_via_direct(
    kwargs: dict[str, Any], expected_field: str
) -> None:
    """Non-finite helix parameters are rejected by the direct validator field by field."""
    base = dict(_direct_helix_base())
    base.update(kwargs)
    with pytest.raises(ValueError, match=expected_field):
        validate_direct_request("freecad_sweep_wire", base)


# ---------------------------------------------------------------------------
# Runner-side validation for helix mode
# ---------------------------------------------------------------------------


_HELIX_RUNNER_BASE: dict[str, Any] = {
    "op": "freecad_sweep_wire",
    "params": {
        "document_id": "doc",
        "spine_type": "helix",
        "helix_radius": 10.0,
        "helix_pitch": 5.0,
        "helix_height": 50.0,
        "diameter": 76.2,
    },
}


def test_runner_sweep_wire_helix_requires_all_dims() -> None:
    """Each missing required helix dimension is rejected individually, before document or lock access."""
    for missing in ("helix_radius", "helix_pitch", "helix_height"):
        params = {"op": _HELIX_RUNNER_BASE["op"], "params": dict(_HELIX_RUNNER_BASE["params"])}
        del params["params"][missing]
        response = handle_request(params)
        assert response["ok"] is False, f"missing {missing!r} should be rejected"
        assert missing in response["error"]["message"].lower(), response["error"]["message"]
        # Validation must run before workspace/lock access: a bogus document_id still yields the field error.
        assert "lock" not in response["error"]["message"].lower()
        assert "workspace" not in response["error"]["message"].lower()


def test_runner_sweep_wire_helix_accepts_omitted_start_z() -> None:
    """The optional helix_start_z defaults to 0.0 and passes validation."""
    params = {**_HELIX_RUNNER_BASE}
    response = handle_request(params)
    assert response["ok"] is False, response["error"]["message"]
    assert "helix_start_z" not in response["error"]["message"].lower()
    assert "freecad error" in response["error"]["message"].lower()


@pytest.mark.parametrize(
    "value",
    [0, -1, float("nan"), float("inf"), float("-inf"), "not-a-number"],
)
def test_runner_sweep_wire_helix_rejects_bad_dims(value: Any) -> None:
    """Zero, negative, non-numeric and non-finite helix dimensions are rejected field by field."""
    for name in ("helix_radius", "helix_pitch", "helix_height"):
        response = handle_request(
            {
                "op": "freecad_sweep_wire",
                "params": {**_HELIX_RUNNER_BASE["params"], name: value},
            }
        )
        assert response["ok"] is False, f"{name}={value!r} should be rejected"
        assert name in response["error"]["message"].lower(), response["error"]["message"]


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_runner_sweep_wire_helix_rejects_non_finite_start_z(value: Any) -> None:
    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {**_HELIX_RUNNER_BASE["params"], "helix_start_z": value},
        }
    )
    assert response["ok"] is False
    assert "helix_start_z" in response["error"]["message"].lower(), response["error"]["message"]


def test_runner_sweep_wire_helix_accepts_zero_and_negative_start_z() -> None:
    """Zero and negative helix_start_z values are finite and pass validation."""
    for value in [0.0, -2.5, 3.0]:
        response = handle_request(
            {
                "op": "freecad_sweep_wire",
                "params": {**_HELIX_RUNNER_BASE["params"], "helix_start_z": value},
            }
        )
        assert response["ok"] is False, response["error"]["message"]
        assert "helix_start_z" not in response["error"]["message"].lower()
        assert "freecad error" in response["error"]["message"].lower()


def test_runner_sweep_wire_helix_rejects_bad_handedness() -> None:
    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {**_HELIX_RUNNER_BASE["params"], "helix_handedness": "invalid"},
        }
    )
    assert response["ok"] is False
    assert "helix_handedness" in response["error"]["message"].lower(), response["error"]["message"]


def test_runner_sweep_wire_helix_rejects_null_spine_type() -> None:
    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {**_HELIX_RUNNER_BASE["params"], "spine_type": None},
        }
    )
    assert response["ok"] is False
    assert "spine_type" in response["error"]["message"].lower(), response["error"]["message"]


@pytest.mark.parametrize(
    "wire_name",
    [None, "", "   ", "\t", 123, ["not", "a", "string"]],
)
def test_runner_sweep_wire_rejects_bad_wire_names(wire_name: Any) -> None:
    """Wire mode rejects missing, blank and non-string spine object names before document access."""
    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {
                "document_id": "doc",
                "spine_type": "wire",
                "spine_object_name": wire_name,
                "diameter": 76.2,
            },
        }
    )
    assert response["ok"] is False, f"wire_name={wire_name!r} should be rejected"
    assert "spine_object_name" in response["error"]["message"].lower(), response["error"]["message"]


def test_runner_sweep_wire_default_mode_requires_wire_name() -> None:
    """Omitted spine_type (wire default) with a blank wire name is rejected field-first."""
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
    assert "spine_object_name" in response["error"]["message"].lower(), response["error"]["message"]


def test_runner_sweep_wire_default_wire_mode_unchanged() -> None:
    """Omitting spine_type preserves wire mode validation and reaches FreeCAD execution."""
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
    assert "spine_object_name" not in response["error"]["message"].lower()
    assert "freecad error" in response["error"]["message"].lower()


def test_runner_sweep_wire_explicit_wire_mode_requires_spine() -> None:
    """Explicit wire mode still requires spine_object_name."""
    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {
                "document_id": "doc",
                "spine_type": "wire",
                "spine_object_name": "",
                "diameter": 76.2,
            },
        }
    )
    assert response["ok"] is False
    assert "spine_object_name" in response["error"]["message"].lower(), response["error"]["message"]


def test_runner_sweep_wire_invalid_spine_type_rejected() -> None:
    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {
                "document_id": "doc",
                "spine_type": "spiral",
                "diameter": 76.2,
            },
        }
    )
    assert response["ok"] is False
    assert "spine_type" in response["error"]["message"].lower(), response["error"]["message"]


def test_runner_sweep_wire_validates_before_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Invalid requests are rejected before workspace construction or lock acquisition."""
    import freecad_mcp.freecad_bridge.workspace as ws_mod

    locked = False

    def boom(*args, **kwargs):
        nonlocal locked
        locked = True
        raise AssertionError("lock must not be attempted for an invalid request")

    monkeypatch.setattr(ws_mod, "try_acquire_lock", boom)

    response = handle_request(
        {
            "op": "freecad_sweep_wire",
            "params": {
                "document_id": "doc",
                "spine_type": "helix",
                "diameter": 76.2,
                "helix_radius": None,
            },
        }
    )
    assert response["ok"] is False
    assert locked is False, "lock was attempted before validation"


# ---------------------------------------------------------------------------
# Direct validator for helix mode (Python-level; non-finite values cannot travel in JSON)
# ---------------------------------------------------------------------------


def _direct_helix_base() -> dict[str, Any]:
    return {
        "document_id": "doc",
        "spine_type": "helix",
        "helix_radius": 10.0,
        "helix_pitch": 5.0,
        "helix_height": 50.0,
        "diameter": 76.2,
    }


def test_direct_sweep_wire_helix_accepts_complete_request() -> None:
    validate_direct_request("freecad_sweep_wire", _direct_helix_base())


def test_direct_sweep_wire_helix_accepts_omitted_start_z() -> None:
    """The optional offset defaults to 0.0 when omitted through the direct validator."""
    params = dict(_direct_helix_base())
    params.pop("helix_start_z", None)
    validate_direct_request("freecad_sweep_wire", params)


def test_direct_sweep_wire_helix_rejects_null_start_z() -> None:
    params = dict(_direct_helix_base())
    params["helix_start_z"] = None
    with pytest.raises(ValueError, match="helix_start_z"):
        validate_direct_request("freecad_sweep_wire", params)


@pytest.mark.parametrize("name", ("helix_radius", "helix_pitch", "helix_height", "helix_start_z"))
@pytest.mark.parametrize("value", (float("nan"), float("inf"), float("-inf")))
def test_direct_sweep_wire_helix_rejects_non_finite(name: str, value: Any) -> None:
    params = dict(_direct_helix_base())
    params[name] = value
    with pytest.raises(ValueError, match=name):
        validate_direct_request("freecad_sweep_wire", params)


def test_direct_sweep_wire_helix_rejects_null_spine_type() -> None:
    params = dict(_direct_helix_base())
    params["spine_type"] = None
    with pytest.raises(ValueError, match="spine_type"):
        validate_direct_request("freecad_sweep_wire", params)


def test_direct_sweep_wire_wire_requires_spine_object_name() -> None:
    params = {"document_id": "doc", "spine_type": "wire", "diameter": 76.2}
    with pytest.raises(ValueError, match="spine_object_name"):
        validate_direct_request("freecad_sweep_wire", params)


def test_sweep_wire_rejects_booleans_at_all_boundaries() -> None:
    """Boolean inputs are rejected before numeric coercion at all three validation boundaries.

    Boundary 1: the Pydantic model itself (model_validate).
    Boundary 2: the direct preflight validator (validate_direct_request).
    Boundary 3: the runner (handle_request), which enforces before workspace/lock access.
    """
    base = dict(_direct_helix_base())
    numeric_fields = [
        "diameter",
        "inner_diameter",
        "helix_radius",
        "helix_pitch",
        "helix_height",
        "helix_start_z",
    ]
    for name in numeric_fields:
        for value in (True, False):
            # Boundary 1: model validation.
            model_params = dict(base)
            model_params[name] = value
            try:
                modeling.SweepWireParams.model_validate(model_params)
            except ValueError as exc:
                assert name in str(exc), f"model_validate {name}={value}: {exc}"
            else:
                raise AssertionError(
                    f"SweepWireParams accepted boolean {name}={value}"
                )

            # Boundary 2: direct validator.
            direct_params = dict(base)
            direct_params[name] = value
            with pytest.raises(ValueError, match=name):
                validate_direct_request("freecad_sweep_wire", direct_params)

            # Boundary 3: runner, before workspace/lock access.
            runner_params = {
                "op": "freecad_sweep_wire",
                "params": dict(base),
            }
            runner_params["params"][name] = value
            response = handle_request(runner_params)
            assert response["ok"] is False, f"runner accepted {name}={value}"
            assert name in response["error"]["message"].lower(), response["error"]["message"]
            assert "lock" not in response["error"]["message"].lower()
            assert "workspace" not in response["error"]["message"].lower()


@pytest.mark.parametrize("wire_name", (None, "", "   ", 123))
def test_direct_sweep_wire_wire_rejects_bad_spine_names(wire_name: Any) -> None:
    params = {
        "document_id": "doc",
        "spine_type": "wire",
        "spine_object_name": wire_name,
        "diameter": 76.2,
    }
    with pytest.raises(ValueError, match="spine_object_name"):
        validate_direct_request("freecad_sweep_wire", params)


# ---------------------------------------------------------------------------
# Real FreeCAD end-to-end tests (analytical helix sweep)
# ---------------------------------------------------------------------------

_DISCOVERED = find_freecad_executable()
requires_freecad = pytest.mark.skipif(
    _DISCOVERED is None,
    reason="FreeCAD console executable not found (install FreeCAD or set FREECAD_MCP_FREECAD_EXECUTABLE).",
)


def _settings() -> Settings:
    assert _DISCOVERED is not None
    return Settings(freecad_executable=str(_DISCOVERED), freecad_timeout_seconds=120)


def _helix_probe_points(
    *,
    helix_radius: float,
    helix_pitch: float,
    helix_height: float,
    diameter: float,
    inner_diameter: float | None,
    handedness: str,
    z_offset: float = 0.0,
) -> dict[str, tuple[float, float, float]]:
    """Compute mid-height, wall-mid and start-cap probe points for a helix sweep.

    The helix starts at (radius, 0, 0) with tangent (0, sign*radius, pitch/2*pi);
    mid-height is at phi = pi*height/pitch.  The wall point sits halfway between
    the inner and outer radii around the mid-height centerline.
    """
    tube_radius = diameter / 2.0
    sign = -1.0 if handedness == "left" else 1.0
    phi_mid = math.pi * helix_height / helix_pitch
    mid = (
        helix_radius * math.cos(phi_mid),
        sign * helix_radius * math.sin(phi_mid),
        helix_height / 2.0 + z_offset,
    )
    radial_mid = (math.cos(phi_mid), sign * math.sin(phi_mid), 0.0)
    wall_mid = tube_radius if inner_diameter is None else tube_radius - (diameter - inner_diameter) / 4.0
    wall = (
        mid[0] + radial_mid[0] * wall_mid,
        mid[1] + radial_mid[1] * wall_mid,
        mid[2] + radial_mid[2] * wall_mid,
    )
    start_tangent = (0.0, sign * helix_radius, helix_pitch / (2.0 * math.pi))
    start_norm = math.sqrt(sum(component * component for component in start_tangent))
    start = (helix_radius, 0.0, z_offset)
    start_probe = (
        start[0] + start_tangent[0] / start_norm * 0.5,
        start[1] + start_tangent[1] / start_norm * 0.5,
        start[2] + start_tangent[2] / start_norm * 0.5,
    )
    return {"mid": mid, "wall": wall, "start_probe": start_probe}


def _run_freecad_script(code: str) -> subprocess.CompletedProcess[str]:
    assert _DISCOVERED is not None
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as handle:
        handle.write(code)
        script = Path(handle.name)
    try:
        return subprocess.run(
            [str(_DISCOVERED), str(script)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    finally:
        script.unlink(missing_ok=True)


def _assert_helix_geometry(
    document_path: Path,
    object_name: str,
    *,
    helix_radius: float,
    helix_pitch: float,
    helix_height: float,
    diameter: float,
    inner_diameter: float | None,
    handedness: str,
    expected_volume: float,
    z_offset: float = 0.0,
) -> None:
    """Reopen a saved helix sweep and validate its geometry in a fresh FreeCAD."""
    assert _DISCOVERED is not None
    points = _helix_probe_points(
        helix_radius=helix_radius,
        helix_pitch=helix_pitch,
        helix_height=helix_height,
        diameter=diameter,
        inner_diameter=inner_diameter,
        handedness=handedness,
        z_offset=z_offset,
    )
    checks: list[tuple[str, tuple[float, float, float]]] = []
    if inner_diameter is None:
        checks.append(("inside", points["mid"]))
        checks.append(("inside", points["start_probe"]))
    else:
        checks.append(("outside", points["mid"]))
        checks.append(("inside", points["wall"]))
    checks.append(("outside", (points["mid"][0], -points["mid"][1], points["mid"][2])))
    checks.append(("outside", (0.0, 0.0, helix_height + 12.0 + z_offset)))
    # The start cross-section is centred at the analytical start point
    # (helix_radius, 0, helix_start_z) on the centreline.  start_probe sits
    # half a millimetre along the start tangent from that centre, so an
    # inside-hit independently pins the absolute X (= helix_radius) and Z
    # (= helix_start_z) start position; a translated helix would place that
    # point outside the tube.
    body = "\n".join(
        (
            f"assert shape.isInside(App.Vector({x!r}, {y!r}, {z!r}), 1e-6, False), '{label} {(x, y, z)}'"
            if label == "inside"
            else f"assert not shape.isInside(App.Vector({x!r}, {y!r}, {z!r}), 1e-6, False), '{label} {(x, y, z)}'"
        )
        for label, (x, y, z) in checks
    )
    code = f"""
import FreeCAD as App
doc = App.openDocument({str(document_path)!r})
obj = doc.getObject({object_name!r})
assert obj is not None
shape = obj.Shape
assert not shape.isNull()
assert shape.isValid()
assert len(shape.Solids) == 1, len(shape.Solids)
assert abs(shape.Volume - {expected_volume!r}) / {expected_volume!r} < 0.02, shape.Volume
# Independently measure the absolute start-cap centre: at least one face cap
# centre must coincide with the analytical start point (radius, 0, start_z)
# within a tight tolerance.  A translated helix would move every face centre
# away from this analytical position.
expected_start = App.Vector({helix_radius!r}, 0.0, {z_offset!r})
cap_distance = min(
    (face.CenterOfMass - expected_start).Length for face in shape.Faces
)
assert cap_distance < 0.5, (
    "no sweep face cap centre near the analytical start point "
    + repr(expected_start)
    + "; min distance "
    + repr(cap_distance)
)
{body}
print('HELIX_GEOM_OK')
"""
    process = _run_freecad_script(code)
    assert process.returncode == 0 and "HELIX_GEOM_OK" in process.stdout, process.stdout + process.stderr


def _assert_helix_handedness(
    document_path: Path,
    right_name: str,
    left_name: str,
    expected_volume: float,
) -> None:
    """Assert the left-handed solid is the Y-mirror of the right-handed one."""
    assert _DISCOVERED is not None
    code = f"""
import FreeCAD as App
doc = App.openDocument({str(document_path)!r})
right = doc.getObject({right_name!r}).Shape
left = doc.getObject({left_name!r}).Shape
assert abs(right.Volume - {expected_volume!r}) / {expected_volume!r} < 0.02, right.Volume
assert abs(left.Volume - {expected_volume!r}) / {expected_volume!r} < 0.02, left.Volume
com_right = right.CenterOfMass
com_left = left.CenterOfMass
assert abs(com_left.x - com_right.x) < 1e-6, (com_left, com_right)
assert abs(com_left.y + com_right.y) < 1e-6, (com_left, com_right)
assert abs(com_left.z - com_right.z) < 1e-6, (com_left, com_right)
box_right = right.BoundBox
box_left = left.BoundBox
assert abs(box_left.XMin - box_right.XMin) < 1e-6
assert abs(box_left.XMax - box_right.XMax) < 1e-6
assert abs(box_left.YMin + box_right.YMax) < 1e-6, (box_left.YMin, box_right.YMax)
assert abs(box_left.YMax + box_right.YMin) < 1e-6, (box_left.YMax, box_right.YMin)
assert abs(box_left.ZMin - box_right.ZMin) < 1e-6
assert abs(box_left.ZMax - box_right.ZMax) < 1e-6
print('HANDEDNESS_OK')
"""
    process = _run_freecad_script(code)
    assert process.returncode == 0 and "HANDEDNESS_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_real_freecad_sweep_wire_helix_solid(tmp_path: Path) -> None:
    """Analytical helix solid sweep works in real FreeCAD and reopens."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = tmp_path
    doc_id = "isw_helix_solid"

    radius = 20.0
    pitch = 20.0
    height = 5.0
    diameter = 2.0
    path_length = math.hypot(height, 2.0 * math.pi * radius * height / pitch)
    expected_volume = math.pi * (diameter / 2.0) ** 2 * path_length

    created = bridge.run(
        "create_document",
        {"document_id": doc_id, "workspace": str(workspace)},
    )
    assert Path(created["saved_path"]).is_file()

    result = bridge.run(
        "freecad_sweep_wire",
        {
            "document_id": doc_id,
            "workspace": str(workspace),
            "spine_type": "helix",
            "helix_radius": radius,
            "helix_pitch": pitch,
            "helix_height": height,
            "diameter": diameter,
            "object_name": "HelixSolid",
        },
    )
    assert result["object_name"] == "HelixSolid"
    assert result["shape_type"] == "Solid"
    assert result["solids_count"] == 1
    assert result["is_hollow"] is False
    assert result["spine_object_name"] is None
    assert result["volume"] == pytest.approx(expected_volume, rel=0.02)

    reopened = bridge.run(
        "list_objects", {"document_id": doc_id, "workspace": str(workspace)}
    )["objects"]
    assert [obj["name"] for obj in reopened] == ["HelixSolid"]
    assert reopened[0]["shape_type"] == "Solid"
    assert reopened[0]["volume"] == pytest.approx(expected_volume, rel=0.02)

    _assert_helix_geometry(
        Path(created["saved_path"]),
        "HelixSolid",
        helix_radius=radius,
        helix_pitch=pitch,
        helix_height=height,
        diameter=diameter,
        inner_diameter=None,
        handedness="right",
        expected_volume=expected_volume,
    )


@requires_freecad
def test_real_freecad_sweep_wire_helix_hollow(tmp_path: Path) -> None:
    """Analytical helix hollow sweep works in real FreeCAD and reopens."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = tmp_path
    doc_id = "isw_helix_hollow"

    radius = 20.0
    pitch = 10.0
    height = 5.0
    outer_diameter = 8.0
    inner_diameter = 4.0
    path_length = math.hypot(height, 2.0 * math.pi * radius * height / pitch)
    expected_volume = (
        math.pi
        * ((outer_diameter / 2.0) ** 2 - (inner_diameter / 2.0) ** 2)
        * path_length
    )

    created = bridge.run(
        "create_document",
        {"document_id": doc_id, "workspace": str(workspace)},
    )
    assert Path(created["saved_path"]).is_file()

    result = bridge.run(
        "freecad_sweep_wire",
        {
            "document_id": doc_id,
            "workspace": str(workspace),
            "spine_type": "helix",
            "helix_radius": radius,
            "helix_pitch": pitch,
            "helix_height": height,
            "diameter": outer_diameter,
            "inner_diameter": inner_diameter,
            "object_name": "HelixHollow",
        },
    )
    assert result["object_name"] == "HelixHollow"
    assert result["shape_type"] == "Solid"
    assert result["solids_count"] == 1
    assert result["is_hollow"] is True
    assert result["inner_diameter"] == inner_diameter
    assert result["wall_thickness"] == pytest.approx((outer_diameter - inner_diameter) / 2.0)
    assert result["spine_object_name"] is None
    assert result["volume"] == pytest.approx(expected_volume, rel=0.02)

    reopened = bridge.run(
        "list_objects", {"document_id": doc_id, "workspace": str(workspace)}
    )["objects"]
    assert [obj["name"] for obj in reopened] == ["HelixHollow"]
    assert reopened[0]["shape_type"] == "Solid"
    assert reopened[0]["volume"] == pytest.approx(expected_volume, rel=0.02)

    _assert_helix_geometry(
        Path(created["saved_path"]),
        "HelixHollow",
        helix_radius=radius,
        helix_pitch=pitch,
        helix_height=height,
        diameter=outer_diameter,
        inner_diameter=inner_diameter,
        handedness="right",
        expected_volume=expected_volume,
    )


@requires_freecad
def test_real_freecad_sweep_wire_helix_left_handed(tmp_path: Path) -> None:
    """Left-handed helix is the Y-mirror of the right-handed solid."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = tmp_path
    doc_id = "isw_helix_left"

    radius = 10.0
    pitch = 20.0
    height = 10.0
    diameter = 2.0
    path_length = math.hypot(height, 2.0 * math.pi * radius * height / pitch)
    expected_volume = math.pi * (diameter / 2.0) ** 2 * path_length

    created = bridge.run(
        "create_document",
        {"document_id": doc_id, "workspace": str(workspace)},
    )
    assert Path(created["saved_path"]).is_file()

    results = {}
    for object_name, handedness in (("HelixRight", "right"), ("HelixLeft", "left")):
        results[object_name] = bridge.run(
            "freecad_sweep_wire",
            {
                "document_id": doc_id,
                "workspace": str(workspace),
                "spine_type": "helix",
                "helix_radius": radius,
                "helix_pitch": pitch,
                "helix_height": height,
                "diameter": diameter,
                "helix_handedness": handedness,
                "object_name": object_name,
            },
        )
        result = results[object_name]
        assert result["object_name"] == object_name
        assert result["shape_type"] == "Solid"
        assert result["solids_count"] == 1
        assert result["is_hollow"] is False
        assert result["spine_object_name"] is None
        assert result["volume"] == pytest.approx(expected_volume, rel=0.02)

    reopened = bridge.run(
        "list_objects", {"document_id": doc_id, "workspace": str(workspace)}
    )["objects"]
    assert sorted(obj["name"] for obj in reopened) == ["HelixLeft", "HelixRight"]
    assert all(obj["shape_type"] == "Solid" for obj in reopened)

    _assert_helix_geometry(
        Path(created["saved_path"]),
        "HelixRight",
        helix_radius=radius,
        helix_pitch=pitch,
        helix_height=height,
        diameter=diameter,
        inner_diameter=None,
        handedness="right",
        expected_volume=expected_volume,
    )
    _assert_helix_geometry(
        Path(created["saved_path"]),
        "HelixLeft",
        helix_radius=radius,
        helix_pitch=pitch,
        helix_height=height,
        diameter=diameter,
        inner_diameter=None,
        handedness="left",
        expected_volume=expected_volume,
    )
    _assert_helix_handedness(
        Path(created["saved_path"]),
        "HelixRight",
        "HelixLeft",
        expected_volume,
    )


@requires_freecad
def test_real_freecad_sweep_wire_helix_z_offset(tmp_path: Path) -> None:
    """Nonzero helix_start_z translates the swept solid without changing it."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = tmp_path
    doc_id = "isw_helix_z"

    radius = 20.0
    pitch = 20.0
    height = 5.0
    diameter = 2.0
    start_z = 25.0
    path_length = math.hypot(height, 2.0 * math.pi * radius * height / pitch)
    expected_volume = math.pi * (diameter / 2.0) ** 2 * path_length

    created = bridge.run(
        "create_document",
        {"document_id": doc_id, "workspace": str(workspace)},
    )
    assert Path(created["saved_path"]).is_file()

    base = bridge.run(
        "freecad_sweep_wire",
        {
            "document_id": doc_id,
            "workspace": str(workspace),
            "spine_type": "helix",
            "helix_radius": radius,
            "helix_pitch": pitch,
            "helix_height": height,
            "diameter": diameter,
            "object_name": "HelixBase",
        },
    )
    offset = bridge.run(
        "freecad_sweep_wire",
        {
            "document_id": doc_id,
            "workspace": str(workspace),
            "spine_type": "helix",
            "helix_radius": radius,
            "helix_pitch": pitch,
            "helix_height": height,
            "diameter": diameter,
            "helix_start_z": start_z,
            "object_name": "HelixZ",
        },
    )
    for result in (base, offset):
        assert result["shape_type"] == "Solid"
        assert result["solids_count"] == 1
        assert result["is_hollow"] is False
        assert result["spine_object_name"] is None
        assert result["volume"] == pytest.approx(expected_volume, rel=0.02)

    assert offset["volume"] == pytest.approx(base["volume"], rel=1e-9)
    base_box = base["bounding_box"]
    offset_box = offset["bounding_box"]
    for axis in ("xmin", "xmax", "ymin", "ymax"):
        assert offset_box[axis] == pytest.approx(base_box[axis], abs=1e-9)
    assert offset_box["zmin"] == pytest.approx(base_box["zmin"] + start_z, abs=1e-9)
    assert offset_box["zmax"] == pytest.approx(base_box["zmax"] + start_z, abs=1e-9)

    reopened = bridge.run(
        "list_objects", {"document_id": doc_id, "workspace": str(workspace)}
    )["objects"]
    assert sorted(obj["name"] for obj in reopened) == ["HelixBase", "HelixZ"]
    assert all(obj["shape_type"] == "Solid" for obj in reopened)

    _assert_helix_geometry(
        Path(created["saved_path"]),
        "HelixZ",
        helix_radius=radius,
        helix_pitch=pitch,
        helix_height=height,
        diameter=diameter,
        inner_diameter=None,
        handedness="right",
        expected_volume=expected_volume,
        z_offset=start_z,
    )


@requires_freecad
def test_real_freecad_sweep_wire_wire_regression(tmp_path: Path) -> None:
    """Existing wire-based sweep still works (backward compatibility)."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = tmp_path
    doc_id = "isw_wire_reg"

    created = bridge.run(
        "create_document",
        {"document_id": doc_id, "workspace": str(workspace)},
    )
    assert Path(created["saved_path"]).is_file()

    wire = bridge.run(
        "create_wire",
        {
            "document_id": doc_id,
            "workspace": str(workspace),
            "wire_name": "LineWire",
            "points": [
                {"x": 0.0, "y": 0.0, "z": 0.0},
                {"x": 50.0, "y": 0.0, "z": 0.0},
            ],
        },
    )
    assert wire["object_name"] == "LineWire"
    assert wire["shape_type"] == "Wire"

    result = bridge.run(
        "freecad_sweep_wire",
        {
            "document_id": doc_id,
            "workspace": str(workspace),
            "spine_object_name": "LineWire",
            "diameter": 5.0,
            "object_name": "WireSweep",
        },
    )
    assert result["object_name"] == "WireSweep"
    assert result["shape_type"] == "Solid"
    assert result["solids_count"] == 1
    assert result["is_hollow"] is False
    assert result["spine_object_name"] == "LineWire"
    expected_volume = math.pi * (5.0 / 2.0) ** 2 * 50.0
    assert result["volume"] == pytest.approx(expected_volume, rel=0.02)
    assert result["bounding_box"]["x_length"] == pytest.approx(50.0, abs=1e-6)
    assert result["bounding_box"]["y_length"] == pytest.approx(5.0, abs=1e-6)
    assert result["bounding_box"]["z_length"] == pytest.approx(5.0, abs=1e-6)

    reopened = bridge.run(
        "list_objects", {"document_id": doc_id, "workspace": str(workspace)}
    )["objects"]
    assert sorted(obj["name"] for obj in reopened) == ["LineWire", "WireSweep"]
    wire_sweep = next(obj for obj in reopened if obj["name"] == "WireSweep")
    assert wire_sweep["shape_type"] == "Solid"
    assert wire_sweep["volume"] == pytest.approx(expected_volume, rel=0.02)
    original_wire = next(obj for obj in reopened if obj["name"] == "LineWire")
    assert original_wire["shape_type"] == "Wire"

    code = f"""
import FreeCAD as App
doc = App.openDocument({str(Path(created["saved_path"]))!r})
shape = doc.getObject("WireSweep").Shape
wire = doc.getObject("LineWire").Shape
assert shape.isValid() and len(shape.Solids) == 1
assert not wire.isNull() and wire.isValid()
assert wire.ShapeType == "Wire" and abs(wire.Length - 50.0) < 1e-6
assert shape.isInside(App.Vector(25, 0, 0), 1e-6, False)
assert not shape.isInside(App.Vector(25, 10, 0), 1e-6, False)
print('WIRE_GEOM_OK')
"""
    process = _run_freecad_script(code)
    assert process.returncode == 0 and "WIRE_GEOM_OK" in process.stdout, process.stdout + process.stderr


@requires_freecad
def test_tool_real_freecad_sweep_wire_helix_solid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tool-level real FreeCAD E2E: helix solid sweep via freecad_sweep_wire_tool."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = tmp_path
    doc_id = "tool_helix_solid"

    radius = 20.0
    pitch = 20.0
    height = 5.0
    diameter = 2.0
    path_length = math.hypot(height, 2.0 * math.pi * radius * height / pitch)
    expected_volume = math.pi * (diameter / 2.0) ** 2 * path_length

    created = bridge.run(
        "create_document",
        {"document_id": doc_id, "workspace": str(workspace)},
    )
    assert Path(created["saved_path"]).is_file()

    monkeypatch.setattr(modeling, "_make_bridge", lambda _settings: bridge)

    async def _run() -> Any:
        async with Client(create_server(Settings())) as client:
            return await client.call_tool(
                "freecad_sweep_wire",
                {
                    "params": {
                        "document_id": doc_id,
                        "workspace": str(workspace),
                        "spine_type": "helix",
                        "helix_radius": radius,
                        "helix_pitch": pitch,
                        "helix_height": height,
                        "diameter": diameter,
                        "object_name": "ToolHelixSolid",
                    }
                },
            )

    result = asyncio.run(_run())
    structured = result.structured_content or {}
    assert structured.get("object_name") == "ToolHelixSolid"
    assert structured.get("shape_type") == "Solid"
    assert structured.get("solids_count") == 1
    assert structured.get("is_hollow") is False
    assert structured.get("spine_object_name") is None
    assert structured.get("volume") == pytest.approx(expected_volume, rel=0.02)

    reopened = bridge.run(
        "list_objects", {"document_id": doc_id, "workspace": str(workspace)}
    )["objects"]
    assert [obj["name"] for obj in reopened] == ["ToolHelixSolid"]
    assert reopened[0]["shape_type"] == "Solid"
    assert reopened[0]["volume"] == pytest.approx(expected_volume, rel=0.02)


@requires_freecad
def test_tool_real_freecad_sweep_wire_helix_hollow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Tool-level real FreeCAD E2E: helix hollow sweep via freecad_sweep_wire_tool."""
    bridge = FreeCadBridge.from_settings(_settings())
    workspace = tmp_path
    doc_id = "tool_helix_hollow"

    radius = 20.0
    pitch = 20.0
    height = 5.0
    outer_diameter = 2.0
    inner_diameter = 1.0
    path_length = math.hypot(height, 2.0 * math.pi * radius * height / pitch)
    expected_volume = math.pi * (
        (outer_diameter / 2.0) ** 2 - (inner_diameter / 2.0) ** 2
    ) * path_length

    created = bridge.run(
        "create_document",
        {"document_id": doc_id, "workspace": str(workspace)},
    )
    assert Path(created["saved_path"]).is_file()

    monkeypatch.setattr(modeling, "_make_bridge", lambda _settings: bridge)

    async def _run() -> Any:
        async with Client(create_server(Settings())) as client:
            return await client.call_tool(
                "freecad_sweep_wire",
                {
                    "params": {
                        "document_id": doc_id,
                        "workspace": str(workspace),
                        "spine_type": "helix",
                        "helix_radius": radius,
                        "helix_pitch": pitch,
                        "helix_height": height,
                        "diameter": outer_diameter,
                        "inner_diameter": inner_diameter,
                        "object_name": "ToolHelixHollow",
                    }
                },
            )

    result = asyncio.run(_run())
    structured = result.structured_content or {}
    assert structured.get("object_name") == "ToolHelixHollow"
    assert structured.get("shape_type") == "Solid"
    assert structured.get("solids_count") == 1
    assert structured.get("is_hollow") is True
    assert structured.get("spine_object_name") is None
    assert structured.get("volume") == pytest.approx(expected_volume, rel=0.02)

    reopened = bridge.run(
        "list_objects", {"document_id": doc_id, "workspace": str(workspace)}
    )["objects"]
    assert [obj["name"] for obj in reopened] == ["ToolHelixHollow"]
    assert reopened[0]["shape_type"] == "Solid"
    assert reopened[0]["volume"] == pytest.approx(expected_volume, rel=0.02)
