"""Regression tests for the MCP modeling-tool bridge helper.

These verify the parent-side failure propagation: a bare success payload is
accepted, legacy nested envelopes still work, and every failure becomes a
``CallToolResult`` with ``is_error=True`` carrying a JSON diagnostic
(error_type/message) rather than a successful tool result.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent

from freecad_mcp.tools import modeling
from freecad_mcp.tools.modeling import _run_bridge_op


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


@pytest.mark.parametrize("extra", [
    {"body_name": "BaseBody"}, {"body_name": "MissingBody"}, {},
    {"body_name": None}, {"body_name": ""},
], ids=["valid", "missing", "omitted", "null", "empty"])
def test_create_sketch_forwards_non_null_body_name(
    monkeypatch: pytest.MonkeyPatch, extra: dict[str, str | None]
) -> None:
    bridge = _FakeBridge(result={"sketch_name": "Profile"})
    monkeypatch.setattr(modeling, "_make_bridge", lambda settings: bridge)
    server = MCPServer("test")
    modeling._register_tools(server, modeling.Settings())
    params = {"document_id": "demo", "sketch_name": "Profile"}
    asyncio.run(server.call_tool("create_sketch", {"params": {**params, **extra}}))
    (op, payload, _), = bridge.calls
    assert op == "create_sketch"
    expected = {**params, "workspace": ""}
    if (name := extra.get("body_name")) is not None:
        expected["body_name"] = name
    assert payload == expected


def test_run_bridge_op_accepts_bare_success_payload() -> None:
    payload = {"document_id": "demo", "objects": []}
    bridge = _FakeBridge(result=payload)

    assert _run_bridge_op(bridge, "list_objects", {"document_id": "demo"}) == payload


def test_run_bridge_op_unwraps_legacy_nested_success_payload() -> None:
    payload = {"document_id": "demo", "object_name": "Tank1"}
    bridge = _FakeBridge(result={"ok": True, "op": "tank", "result": payload})

    assert _run_bridge_op(bridge, "tank", {"document_id": "demo"}) == payload


def test_run_bridge_op_raises_on_nested_error_envelope() -> None:
    bridge = _FakeBridge(
        result={
            "ok": False,
            "op": "tank",
            "error": {"type": "OSError", "message": "Invalid project file"},
        }
    )

    result = _run_bridge_op(bridge, "tank", {"document_id": "demo"})

    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    content = result.content[0]
    assert isinstance(content, TextContent)
    diagnostic = json.loads(content.text)
    assert diagnostic["error_type"] == "OSError"
    assert "Invalid project file" in diagnostic["message"]


def test_run_bridge_op_raises_on_nested_string_error() -> None:
    bridge = _FakeBridge(
        result={"ok": False, "op": "tank", "error": "FreeCAD error: boom"}
    )

    result = _run_bridge_op(bridge, "tank", {"document_id": "demo"})

    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    content = result.content[0]
    assert isinstance(content, TextContent)
    diagnostic = json.loads(content.text)
    assert diagnostic["error_type"] == "Error"
    assert "FreeCAD error: boom" in diagnostic["message"]


def test_run_bridge_op_raises_on_minimal_nested_error_envelope() -> None:
    bridge = _FakeBridge(result={"ok": False, "op": "tank"})

    result = _run_bridge_op(bridge, "tank", {"document_id": "demo"})

    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    content = result.content[0]
    assert isinstance(content, TextContent)
    diagnostic = json.loads(content.text)
    assert diagnostic["error_type"] == "Error"
    assert diagnostic["message"] == "FreeCAD operation failed"


def test_run_bridge_op_rejects_non_boolean_nested_ok() -> None:
    bridge = _FakeBridge(result={"ok": "false", "error": "boom"})

    result = _run_bridge_op(bridge, "tank", {"document_id": "demo"})

    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    content = result.content[0]
    assert isinstance(content, TextContent)
    diagnostic = json.loads(content.text)
    assert diagnostic["error_type"] == "BridgeError"
    assert "non-boolean" in diagnostic["message"]


def test_run_bridge_op_wraps_bridge_exception() -> None:
    bridge = _FakeBridge(error=RuntimeError("nope"))

    result = _run_bridge_op(bridge, "tank", {"document_id": "demo"})

    assert isinstance(result, CallToolResult)
    assert result.is_error is True
    content = result.content[0]
    assert isinstance(content, TextContent)
    diagnostic = json.loads(content.text)
    assert diagnostic["error_type"] == "RuntimeError"
    assert "Bridge operation 'tank' failed" in diagnostic["message"]
    assert "nope" in diagnostic["message"]
