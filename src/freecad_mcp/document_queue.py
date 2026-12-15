"""Admission control for document tools on one MCP server event loop."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import anyio
from mcp.server.context import CallNext, HandlerResult, ServerRequestContext
from mcp.types import CallToolResult, TextContent

from .freecad_bridge.workspace import WORKSPACE_ENV, Workspace, validate_document_id
from .pathing import to_linux

_DOCUMENT_FIELDS = (
    "document_id", "source_document_id", "target_document_id", "document_id_1", "document_id_2",
)


def _document_keys(params: Mapping[str, Any]) -> frozenset[str]:
    # Artifact inspection intentionally does not synchronize with model/solver writes.
    if params.get("name") == "fem_inspect":
        return frozenset()
    args = params.get("arguments")
    if not isinstance(args, Mapping):
        return frozenset()
    # Modeling tools take a Params model; workflow tools use top-level arguments.
    args = args.get("params", args)
    if not isinstance(args, Mapping):
        return frozenset()

    try:
        ids = {
            validate_document_id(args[field])
            for field in _DOCUMENT_FIELDS if args.get(field) is not None
        }
        if not ids:
            return frozenset()
        raw_workspace = args.get("workspace") or os.environ.get(WORKSPACE_ENV)
        if raw_workspace:
            if os.name != "nt" and isinstance(raw_workspace, str):
                raw_workspace = to_linux(raw_workspace)
            root = Path(os.path.normpath(raw_workspace))
        else:
            root = Workspace.from_env().root
        root = root.resolve()
    except (ValueError, TypeError, OSError, RuntimeError):
        # Preserve the SDK/tool's existing diagnostics for bad arguments/paths.
        return frozenset()
    workspace = Workspace(root)
    return frozenset(os.path.normcase(str(workspace.lock_path(doc_id))) for doc_id in ids)


class _Ticket:
    def __init__(self) -> None:
        self.changed = anyio.Event()


class DocumentQueue:
    """FIFO by middleware arrival for requests sharing any document key.

    Waiters do not occupy SDK worker threads. A ticket must be first on all
    its keys to start, so cross-document calls cannot deadlock or leapfrog.
    All queue mutations are synchronous on the owning event loop.
    """

    def __init__(self, wait_timeout: float) -> None:
        self._wait_timeout = wait_timeout
        self._queues: dict[str, dict[_Ticket, None]] = {}

    async def __call__(
        self, ctx: ServerRequestContext[Any], call_next: CallNext,
    ) -> HandlerResult:
        keys = _document_keys(ctx.params or {}) if ctx.method == "tools/call" else frozenset()
        if not keys:
            return await call_next(ctx)

        ticket = _Ticket()
        for key in keys:
            self._queues.setdefault(key, {})[ticket] = None
        # The loop above must contain no await/yield/callback; it runs on the
        # event-loop thread and its atomicity is what prevents interleaved
        # insertions between concurrent requests. Do not add async operations here.
        try:
            with anyio.move_on_after(self._wait_timeout) as wait:
                while any(next(iter(self._queues[key])) is not ticket for key in keys):
                    await ticket.changed.wait()
                    ticket.changed = anyio.Event()
                # Cancellation may arrive just as the preceding tool exits.
                await anyio.lowlevel.checkpoint_if_cancelled()
            if wait.cancelled_caught:
                return CallToolResult(is_error=True, content=[TextContent(
                    type="text", text=f"Timed out waiting for the document queue ({self._wait_timeout:g}s).",
                )])

            # Never grant the slot to another call while this call can still
            # launch or use a child. Running solver cancellation is unchanged.
            with anyio.CancelScope(shield=True):
                return await call_next(ctx)
        finally:
            for key in keys:
                queue = self._queues[key]
                was_head = next(iter(queue)) is ticket
                del queue[ticket]
                if not queue:
                    del self._queues[key]
                elif was_head:
                    next(iter(queue)).changed.set()
