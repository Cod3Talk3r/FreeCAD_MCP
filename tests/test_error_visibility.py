"""Focused tests for MCP error visibility without invalid structured output."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import patch

from mcp import Client
from mcp.types import CallToolResult, TextContent

import freecad_mcp.tools.modeling as modeling
from freecad_mcp.app.contracts import BuildRequest
from freecad_mcp.app.direct import DirectBackend
from freecad_mcp.config import Settings
from freecad_mcp.freecad_bridge import FreeCadBridge, FreeCadOperationError
from freecad_mcp.server import create_server


# ---------------------------------------------------------------------------
# Requirement 1: successful modeling operation returns existing result structure
# ---------------------------------------------------------------------------

def test_run_bridge_op_success_returns_dict() -> None:
    """Successful bridge op returns a plain dict (existing structure preserved)."""
    bridge = _make_bridge_that_returns({"ok": True, "result": {"type": "Part::Box"}})
    result = modeling._run_bridge_op(bridge, "create_box", {"document_id": "doc1"})
    assert isinstance(result, dict)
    assert result == {"type": "Part::Box"}


# ---------------------------------------------------------------------------
# Requirement 2: FreeCadOperationError produces CallToolResult(is_error=True)
# ---------------------------------------------------------------------------

def test_run_bridge_op_error_returns_call_tool_result() -> None:
    """FreeCadOperationError is converted to CallToolResult with is_error=True."""
    exc = FreeCadOperationError(
        "Object not found",
        error_type="NotFound",
        request_id="req-123",
        stage="lookup",
        details={"object_name": "MissingBox"},
    )
    bridge = _make_bridge_that_raises_direct(exc)
    result = modeling._run_bridge_op(bridge, "inspect_object", {"document_id": "doc1", "object_name": "MissingBox"})

    assert isinstance(result, CallToolResult)
    assert result.is_error is True


# ---------------------------------------------------------------------------
# Requirement 3: all five diagnostic fields survive in structured_content
# ---------------------------------------------------------------------------

def test_error_diagnostics_are_in_text_without_structured_content() -> None:
    """Error text retains bridge diagnostics without violating success schemas."""
    exc = FreeCadOperationError(
        "Object not found",
        error_type="NotFound",
        request_id="req-123",
        stage="lookup",
        details={"object_name": "MissingBox"},
    )
    bridge = _make_bridge_that_raises_direct(exc)
    result = modeling._run_bridge_op(bridge, "inspect_object", {"document_id": "doc1", "object_name": "MissingBox"})

    assert result.structured_content is None
    diagnostic = json.loads(result.content[0].text)
    assert diagnostic["op"] == "inspect_object"
    assert diagnostic["request_id"] == "req-123"
    assert diagnostic["stage"] == "lookup"
    assert diagnostic["error_type"] == "NotFound"
    assert diagnostic["message"] == "Object not found"
    assert diagnostic["details"] == {"object_name": "MissingBox"}
    assert diagnostic["params"] == {"document_id": "doc1", "object_name": "MissingBox"}


# ---------------------------------------------------------------------------
# Requirement 3b: None values for stage and details are preserved
# ---------------------------------------------------------------------------

def test_structured_content_preserves_none_values() -> None:
    """None stage and details remain visible in diagnostic text."""
    exc = FreeCadOperationError(
        "Bridge failed",
        error_type="BridgeError",
        request_id="req-456",
        stage=None,
        details=None,
    )
    bridge = _make_bridge_that_raises_direct(exc)
    result = modeling._run_bridge_op(bridge, "create_box", {"document_id": "doc1"})

    assert result.structured_content is None
    diagnostic = json.loads(result.content[0].text)
    assert diagnostic["request_id"] == "req-456"
    assert diagnostic["stage"] is None
    assert diagnostic["error_type"] == "BridgeError"
    assert diagnostic["message"] == "Bridge failed"
    assert diagnostic["details"] is None


# ---------------------------------------------------------------------------
# Requirement 4: human-readable content contains the exception message
# ---------------------------------------------------------------------------

def test_content_contains_exception_message() -> None:
    """Diagnostic text retains the original exception message."""
    exc = FreeCadOperationError("Something went wrong", error_type="Error")
    bridge = _make_bridge_that_raises_direct(exc)
    result = modeling._run_bridge_op(bridge, "create_box", {"document_id": "doc1"})

    assert len(result.content) == 1
    assert isinstance(result.content[0], TextContent)
    diagnostic = json.loads(result.content[0].text)
    assert diagnostic["message"] == "Something went wrong"


# ---------------------------------------------------------------------------
# Requirement 5: unexpected exception is not converted
# ---------------------------------------------------------------------------

def test_unexpected_exception_not_converted() -> None:
    """Non-FreeCadOperationError exceptions from DirectBackend.execute propagate unchanged."""

    class UnexpectedError(Exception):
        pass

    with patch.object(DirectBackend, "execute", side_effect=UnexpectedError("boom")):
        try:
            modeling._run_bridge_op(_make_bridge(), "create_box", {"document_id": "doc1"})
            assert False, "Expected UnexpectedError to propagate"
        except UnexpectedError:
            pass


# ---------------------------------------------------------------------------
# Requirement 6: actual MCP tool-call path with convert_result=True
# ---------------------------------------------------------------------------

def _make_server(raise_exc: FreeCadOperationError | None) -> Any:
    """Create a server; optionally make FreeCadBridge.run raise FreeCadOperationError."""
    settings = Settings()
    server = create_server(settings)

    if raise_exc is not None:
        def fake_run(self, op: str, params: dict[str, Any], timeout: float | None = None) -> Any:
            raise raise_exc
        patcher = patch.object(FreeCadBridge, "run", fake_run)
        patcher.start()

    return server


async def _call_mcp_tool(server: Any, name: str, arguments: dict[str, Any]) -> Any:
    async with Client(server) as client:
        return await client.call_tool(name, arguments)


def test_mcp_tool_call_path_returns_schema_compatible_error() -> None:
    """Failing typed tool call passes through as text-only isError result."""
    exc = FreeCadOperationError(
        "Object not found",
        error_type="NotFound",
        request_id="req-mcp",
        stage="lookup",
        details={"object_name": "MissingBox"},
    )
    server = _make_server(exc)

    try:
        result = asyncio.run(_call_mcp_tool(server, "inspect_object", {
            "params": {"document_id": "doc1", "object_name": "MissingBox", "workspace": ""},
        }))

        assert result.is_error is True
        assert result.structured_content is None
        diagnostic = json.loads(result.content[0].text)
        assert diagnostic["request_id"] == "req-mcp"
        assert diagnostic["stage"] == "lookup"
        assert diagnostic["error_type"] == "NotFound"
        assert diagnostic["message"] == "Object not found"
        assert diagnostic["details"] == {"object_name": "MissingBox"}
    finally:
        import unittest.mock
        for p in list(unittest.mock._patch._active_patches):  # type: ignore[attr-defined]
            p.stop()


def test_mcp_tool_call_path_success_unchanged() -> None:
    """A successful tool call through the MCP client still returns structured success."""
    server = _make_server(None)

    try:
        result = asyncio.run(_call_mcp_tool(server, "create_document", {
            "params": {"document_id": "test_doc_success", "workspace": ""},
        }))

        assert result.is_error is False
        sc = result.structured_content
        assert sc is not None
        assert sc["document_id"] == "test_doc_success"
    finally:
        import unittest.mock
        for p in list(unittest.mock._patch._active_patches):  # type: ignore[attr-defined]
            p.stop()


# ---------------------------------------------------------------------------
# Requirement 7: output-model validation skipped for error, active for success
# ---------------------------------------------------------------------------

def test_output_validation_skipped_for_error_result() -> None:
    """CallToolResult(is_error=True) bypasses output-model validation in convert_result."""
    from mcp.server.mcpserver.utilities.func_metadata import func_metadata

    exc = FreeCadOperationError(
        "Not found",
        error_type="NotFound",
        request_id="req-val",
        stage=None,
        details=None,
    )
    result = modeling._run_bridge_op(
        _make_bridge_that_raises_direct(exc), "inspect_object", {"document_id": "d", "object_name": "x", "workspace": ""}
    )

    def success_fn() -> dict[str, Any]:
        return {}

    fn_metadata = func_metadata(
        success_fn,
        skip_names=[],
        structured_output=True,
    )

    # Simulate what convert_result does: is_error=True -> skip validation, return as-is
    converted = fn_metadata.convert_result(result)
    assert converted is result
    assert converted.is_error is True
    assert converted.structured_content is None
    diagnostic = json.loads(converted.content[0].text)
    assert diagnostic["request_id"] == "req-val"


def test_output_validation_active_for_success_result() -> None:
    """Successful results go through output-model validation (not passed through unchanged)."""
    from mcp.server.mcpserver.utilities.func_metadata import func_metadata

    def success_fn() -> dict[str, Any]:
        return {"document_id": "doc1", "objects": []}

    fn_metadata = func_metadata(
        success_fn,
        skip_names=[],
        structured_output=True,
    )

    result = {"document_id": "doc1", "objects": []}
    converted = fn_metadata.convert_result(result)
    # Success results are converted (validated against output model), not passed through unchanged
    assert converted is not result  # convert_result builds a new CallToolResult for success
    assert converted.structured_content is not None


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_bridge() -> FreeCadBridge:
    bridge = FreeCadBridge.__new__(FreeCadBridge)
    return bridge


def _make_bridge_that_returns(response: dict[str, Any]) -> FreeCadBridge:
    bridge = _make_bridge()
    bridge.run = lambda op, params, timeout=None: response  # type: ignore[method-assign]
    return bridge


def _make_bridge_that_raises_direct(exc: BaseException) -> FreeCadBridge:
    bridge = _make_bridge()
    bridge.run = lambda op, params, timeout=None: (_ for _ in ()).throw(exc)  # type: ignore[method-assign]
    return bridge
