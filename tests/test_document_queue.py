from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, cast

import anyio
import pytest
from anyio import wait_all_tasks_blocked
from mcp import Client, StdioServerParameters
from mcp.server.context import ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult

from freecad_mcp.config import load_settings
from freecad_mcp.document_queue import DocumentQueue
from freecad_mcp.freecad_bridge.discovery import find_freecad_executable
from freecad_mcp.freecad_bridge import workspace
from freecad_mcp.freecad_bridge.errors import FreeCadLockError
from freecad_mcp.freecad_bridge.workspace import (
    held_document_lock,
    release_lock,
    try_acquire_lock,
)
from freecad_mcp.server import create_server


def test_stale_lock_has_only_one_reclaimer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lock = tmp_path / "model.lock"
    assert try_acquire_lock(lock, pid=111)["status"] == "acquired"
    monkeypatch.setattr(workspace, "_is_process_alive", lambda pid: pid != 111)
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(try_acquire_lock, lock, pid=pid) for pid in (222, 333)]
        winners = [pid for pid, attempt in zip((222, 333), attempts) if attempt.result()["status"] == "acquired"]
    assert len(winners) == 1
    assert release_lock(lock, winners[0])


def test_held_document_lock_releases_on_success(tmp_path: Path) -> None:
    """A lock acquired through held_document_lock is released on clean exit."""
    lock = tmp_path / "held.lock"
    assert not lock.exists()
    with held_document_lock(lock, pid=os.getpid()):
        assert lock.exists()
        assert try_acquire_lock(lock, pid=os.getpid())["status"] == "reacquired"
    assert not lock.exists(), "lock must be released after the context exits"


def test_held_document_lock_releases_on_exception(tmp_path: Path) -> None:
    """A lock acquired through held_document_lock is released when an error propagates."""
    lock = tmp_path / "held_err.lock"
    try:
        with held_document_lock(lock, pid=os.getpid()):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert not lock.exists(), "lock must be released even when the guarded block raises"


def test_held_document_lock_rejects_lock_held_by_another_process(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """held_document_lock raises FreeCadLockError instead of returning a locked status."""
    lock = tmp_path / "held_other.lock"
    assert try_acquire_lock(lock, pid=999)["status"] == "acquired"
    # pid 999 is not alive in this environment; monkeypatch it to look alive so
    # fail-safe semantics (never reclaim an alive owner) are exercised.
    monkeypatch.setattr(workspace, "_is_process_alive", lambda pid: True)
    with pytest.raises(FreeCadLockError):
        with held_document_lock(lock, pid=os.getpid()):
            pytest.fail("should not enter the guarded block")
    # The lock must still be held by the original owner (999), not stolen.
    assert try_acquire_lock(lock, pid=os.getpid())["status"] == "locked"
    assert release_lock(lock, 999)


def _call(name: str = "list_objects", **args: Any) -> ServerRequestContext[Any]:
    return ServerRequestContext(
        session=cast(Any, None), lifespan_context=None, protocol_version="", method="tools/call",
        request_id=1, params={"name": name, "arguments": {"params": args}},
    )


def test_fifo_parallel_keys_and_artifact_bypass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FREECAD_MCP_WORKSPACE", str(tmp_path))

    async def scenario() -> None:
        queue = DocumentQueue(10)
        release = anyio.Event()
        started: list[str] = []

        async def submit(label: str, ctx: ServerRequestContext[Any]) -> None:
            async def tool(_: ServerRequestContext[Any]) -> None:
                started.append(label)
                if label == "A":
                    await release.wait()
            await queue(ctx, tool)

        async with anyio.create_task_group() as group:
            cases = [
                ("A", _call(document_id=" Alpha ")),
                ("B", _call("copy_shape", source_document_id="alpha", target_document_id="beta")),
                ("C", _call(document_id="beta")),
                ("D", _call(document_id="ALPHA", workspace=str(tmp_path / "unused" / ".."))),
                ("E", _call(document_id="gamma")),
                ("F", _call("fem_inspect", document_id="alpha")),
                ("G", _call(document_id="alpha", workspace=str(tmp_path / "another"))),
            ]
            for label, ctx in cases:
                group.start_soon(submit, label, ctx)
                await wait_all_tasks_blocked()
            assert started == ["A", "E", "F", "G"]
            release.set()
        assert started.index("B") < started.index("C")
        assert started.index("B") < started.index("D")
        assert queue._queues == {}

    anyio.run(scenario)


def test_waiting_cancellation_and_timeout_do_not_dispatch() -> None:
    async def scenario() -> None:
        queue = DocumentQueue(0.2)
        ctx = _call(document_id="model")
        release = anyio.Event()
        cancelled = anyio.CancelScope()
        survivor_started = anyio.Event()

        async def holder(_: ServerRequestContext[Any]) -> None:
            await release.wait()

        async def unexpected(_: ServerRequestContext[Any]) -> None:
            pytest.fail("a cancelled or expired waiter ran")

        async def waiter() -> None:
            with cancelled:
                await queue(ctx, unexpected)

        async def survivor(_: ServerRequestContext[Any]) -> None:
            survivor_started.set()

        async with anyio.create_task_group() as group:
            group.start_soon(queue, ctx, holder)
            await wait_all_tasks_blocked()
            group.start_soon(waiter)
            await wait_all_tasks_blocked()
            cancelled.cancel()
            expired = await queue(ctx, unexpected)
            assert isinstance(expired, CallToolResult) and expired.is_error
            assert cancelled.cancelled_caught
            group.start_soon(queue, ctx, survivor)
            await wait_all_tasks_blocked()
            assert not survivor_started.is_set()
            release.set()
        assert survivor_started.is_set()
        assert queue._queues == {}

    anyio.run(scenario)


def test_active_cancellation_cannot_release_slot_while_operation_is_running() -> None:
    async def scenario() -> None:
        queue = DocumentQueue(10)
        ctx = _call(document_id="model")
        cancel = anyio.CancelScope()
        release = anyio.Event()
        order: list[str] = []

        async def fail(_: ServerRequestContext[Any]) -> None:
            await release.wait()
            order.append("failure")
            raise RuntimeError("child failed")

        async def first() -> None:
            with cancel, pytest.raises(RuntimeError, match="child failed"):
                await queue(ctx, fail)

        async def second(_: ServerRequestContext[Any]) -> None:
            order.append("next")

        async with anyio.create_task_group() as group:
            group.start_soon(first)
            await wait_all_tasks_blocked()
            cancel.cancel()
            group.start_soon(queue, ctx, second)
            await wait_all_tasks_blocked()
            assert order == []
            release.set()
        assert order == ["failure", "next"]
        assert queue._queues == {}

    anyio.run(scenario)


@pytest.mark.parametrize("value", ["0", "-1", "inf", "nan", "invalid"])
def test_queue_timeout_config(value: str) -> None:
    with pytest.raises(ValueError, match="DOCUMENT_QUEUE_TIMEOUT_SECONDS"):
        load_settings({"FREECAD_MCP_DOCUMENT_QUEUE_TIMEOUT_SECONDS": value})
    assert load_settings({"FREECAD_MCP_DOCUMENT_QUEUE_TIMEOUT_SECONDS": "12.5"}).document_queue_timeout_seconds == 12.5


def test_mcp_wait_deadline_and_wire_cancellation() -> None:
    async def scenario() -> None:
        server = create_server(load_settings({"FREECAD_MCP_DOCUMENT_QUEUE_TIMEOUT_SECONDS": "0.5"}))
        started = anyio.Event()
        release = anyio.Event()
        calls: list[str] = []

        @server.tool()
        async def queue_probe(document_id: str, label: str) -> str:
            calls.append(label)
            if label == "hold":
                started.set()
                await release.wait()
            return label

        async with Client(server, mode="legacy") as client:
            async def hold() -> None:
                assert not (await client.call_tool("queue_probe", {"document_id": "x", "label": "hold"})).is_error

            async with anyio.create_task_group() as group:
                group.start_soon(hold)
                try:
                    with anyio.fail_after(10):
                        await started.wait()
                        expired = await client.call_tool("queue_probe", {"document_id": "x", "label": "expired"})
                        assert expired.is_error and "document queue" in str(expired.content)
                        with pytest.raises(MCPError, match="timed out|Timeout|timeout"):
                            await client.call_tool("queue_probe", {"document_id": "x", "label": "cancelled"},
                                                   read_timeout_seconds=0.1)
                        # The client emits notifications/cancelled before returning its timeout.
                        await wait_all_tasks_blocked()
                finally:
                    release.set()
                assert not (await client.call_tool("queue_probe", {"document_id": "x", "label": "next"})).is_error
        assert calls == ["hold", "next"]

    anyio.run(scenario)


def test_real_freecad_concurrent_stdio_reads_and_external_lock(tmp_path: Path) -> None:
    exe = find_freecad_executable(load_settings().freecad_executable)
    if exe is None:
        pytest.skip("FreeCAD console executable unavailable")

    async def scenario() -> None:
        params = StdioServerParameters(command=sys.executable, args=["-m", "freecad_mcp"], env={
            "FREECAD_MCP_FREECAD_EXECUTABLE": str(exe), "FREECAD_MCP_WORKSPACE": str(tmp_path),
        })
        async with Client(params, mode="legacy") as client:
            async def call(tool: str, **args: Any) -> CallToolResult:
                return await client.call_tool(tool, {"params": {"document_id": "QueueDoc", **args}})

            created = await call("create_box", object_name="Box")
            assert not created.is_error, created.content
            results: dict[str, CallToolResult] = {}

            async def read(tool: str, **args: Any) -> None:
                results[tool] = await call(tool, **args)

            async with anyio.create_task_group() as group:
                group.start_soon(read, "list_objects")
                group.start_soon(read, "freecad_inspect_document")
                group.start_soon(read, "validate_document")
                group.start_soon(lambda: read("inspect_object", object_name="Box"))
            assert len(results) == 4
            for result in results.values():
                assert not result.is_error, result.content
            info = results["inspect_object"].structured_content
            assert info is not None and info["volume"] == pytest.approx(150.0)

            # The MCP queue cannot reserve access on behalf of another process.
            lock_path = tmp_path / "queuedoc.lock"
            assert try_acquire_lock(lock_path, pid=os.getpid())["status"] == "acquired"
            try:
                rejected = await call("list_objects")
                assert rejected.is_error and "locked" in str(rejected.content)
            finally:
                assert release_lock(lock_path, os.getpid())
            assert not (await call("list_objects")).is_error

            # A subprocess that exits without releasing its document lock must
            # not prevent a later real FreeCAD child from using the document.
            crashed = subprocess.run([sys.executable, "-c", (
                "import os, sys; from pathlib import Path; "
                "from freecad_mcp.freecad_bridge.workspace import try_acquire_lock; "
                "assert try_acquire_lock(Path(sys.argv[1]), pid=os.getpid())['status'] == 'acquired'; "
                "os._exit(17)"
            ), str(lock_path)], timeout=15, check=False)
            assert crashed.returncode == 17 and lock_path.is_file()
            recovered = await call("list_objects")
            assert not recovered.is_error, recovered.content
            assert not lock_path.exists()

    anyio.run(scenario)
