"""Unit tests for the native worker env launcher (no FreeCAD required).

Exercises :class:`NativeWorkerEnv` against fake/real stdout streams that speak
the ``@@S1 `` JSON-RPC protocol.  These tests do not require FreeCAD or
freecad_s1; they verify the launcher, protocol framing (including the
FreeCAD-progress prefix-fragment defect), timeout enforcement, and cleanup.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from freecad_mcp.integrations.taiga.native_worker_env import (
    PROTOCOL_PREFIX,
    NativeWorkerEnv,
    WorkerError,
    WorkerProtocolError,
    WorkerTimeoutError,
)


class _ChunkedStdout:
    """Fake binary stdout whose ``read1`` returns queued chunks, then EOF."""

    def __init__(self, chunks: list[bytes] | None = None) -> None:
        self._chunks = list(chunks or [])
        self._lock = threading.Lock()

    def read1(self, _size: int) -> bytes:
        with self._lock:
            if self._chunks:
                return self._chunks.pop(0)
        # Model an idle-then-closed pipe without spinning.
        time.sleep(0.01)
        return b""


def _response_bytes(resp: dict[str, Any]) -> bytes:
    return (PROTOCOL_PREFIX + json.dumps(resp) + "\n").encode("utf-8")


def _make_fake_proc(
    chunks: list[bytes] | None = None,
    *,
    exit_without_response: bool = False,
    written: list[str] | None = None,
) -> MagicMock:
    """Build a fake Popen that emits queued raw stdout chunks."""
    proc = MagicMock()
    proc.poll.return_value = None
    if exit_without_response:
        proc.poll.return_value = 3

    stdout = MagicMock()
    stdout.buffer = _ChunkedStdout(chunks)
    stdout.closed = False
    proc.stdout = stdout

    sink = written if written is not None else []

    def write_stdin(data: str) -> int:
        sink.append(data)
        return len(data)

    proc.stdin = MagicMock()
    proc.stdin.write = write_stdin
    proc.stdin.flush = MagicMock()
    proc.stdin.closed = False
    proc.wait = MagicMock(return_value=0)
    proc.kill = MagicMock()
    return proc


def _make_env(
    tmp_path: Path,
    proc: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    *,
    timeout: float = 30.0,
) -> NativeWorkerEnv:
    # Create a dummy freecad executable so the is_file() check passes.
    fake = tmp_path / "freecadcmd.exe"
    fake.write_text("fake")
    monkeypatch.setattr(subprocess, "Popen", MagicMock(return_value=proc))
    return NativeWorkerEnv(str(fake), str(tmp_path), timeout=timeout)


_CHILD_WRITES_FILE = (
    "import sys, time\n"
    "data = open(sys.argv[1], 'rb').read()\n"
    "sys.stdout.buffer.write(data)\n"
    "sys.stdout.buffer.flush()\n"
    "time.sleep(120)\n"
)


def _make_child_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    payload: bytes,
    *,
    timeout: float = 0.75,
) -> NativeWorkerEnv:
    """Spawn a real child that writes ``payload`` to stdout and then idles.

    A real subprocess is used so timeout cleanup (kill + reader-thread join) is
    verified against actual Windows pipes rather than mocks.
    """
    payload_path = tmp_path / "payload.bin"
    payload_path.write_bytes(payload)
    fake = tmp_path / "freecadcmd.exe"
    fake.write_text("fake")

    real_popen = subprocess.Popen

    def factory(*_args: Any, **_kwargs: Any) -> Any:
        return real_popen(
            [sys.executable, "-u", "-c", _CHILD_WRITES_FILE, str(payload_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            bufsize=1,
        )

    monkeypatch.setattr(subprocess, "Popen", factory)
    return NativeWorkerEnv(str(fake), str(tmp_path), timeout=timeout)


def test_native_worker_env_protocol_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """reset/step/score round-trip through the @@S1 protocol."""
    responses = [
        {"ok": True, "goal": {"features": []}, "budget": 10,
         "state": {"doc_open": True}, "actions": ["Done"], "expert": ["Done"]},
        {"ok": True, "info": {"done": True}, "state": {"doc_open": True}, "actions": ["Done"]},
        {"ok": True, "iou": 1.0, "match": True},
    ]
    proc = _make_fake_proc([_response_bytes(r) for r in responses])
    env = _make_env(tmp_path, proc, monkeypatch)
    try:
        r = env.reset({"goal": {"features": []}, "start": {}})
        assert r["ok"] is True
        assert r["budget"] == 10

        r = env.step("Done")
        assert r["ok"] is True
        assert r["info"]["done"] is True

        r = env.score()
        assert r["ok"] is True
        assert r["iou"] == 1.0
    finally:
        env.close()


def test_native_worker_env_ignores_noise(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-protocol stdout noise is ignored; @@S1 lines are parsed."""
    chunks = [
        b"Recompute... (50 %)\n",
        b"Recompute......\n\t\t\t\t\t\t(8 %)\n\t\t\t\t\t\t(16 %)\n",
        _response_bytes({"ok": True, "value": 42}),
    ]
    proc = _make_fake_proc(chunks)
    env = _make_env(tmp_path, proc, monkeypatch)
    try:
        r = env.call({"op": "anything"})
        assert r["ok"] is True
        assert r["value"] == 42
    finally:
        env.close()


def test_recv_parses_response_preceded_by_tab_fragment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B3 defect: response appended to an unterminated progress fragment line.

    FreeCAD writes ``\\t\\t\\t\\t\\t\\t(33 %)"`` without a newline, so the worker
    response lands mid-line as ``\\t\\t\\t\\t\\t\\t@@S1 {...}``.  It must parse.
    """
    resp = {"ok": True, "state": {"doc_open": True}, "actions": ["Done"]}
    chunks = [
        b"Recompute......\n\t\t\t\t\t\t(8 %)\n\t\t\t\t\t\t(16 %)\n\t\t\t\t\t\t(33 %)",
        b"\t\t\t\t\t\t" + _response_bytes(resp),
    ]
    proc = _make_fake_proc(chunks)
    env = _make_env(tmp_path, proc, monkeypatch)
    try:
        r = env.call({"op": "step", "action": "Done"})
        assert r["ok"] is True
        assert r["actions"] == ["Done"]
    finally:
        env.close()


def test_recv_parses_response_at_line_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A response at the beginning of a line still parses (normal framing)."""
    proc = _make_fake_proc([_response_bytes({"ok": True, "value": "clean"})])
    env = _make_env(tmp_path, proc, monkeypatch)
    try:
        assert env.call({"op": "observe"})["value"] == "clean"
    finally:
        env.close()


def test_recv_ignores_unrelated_stdout_before_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Arbitrary FreeCAD output before the response is discarded."""
    chunks = [
        b"Loading GUI of Part module...\n",
        b"PartDesign: recompute done\n\t\t\t(50 %)",
        b"  unrelated tail without prefix",
        _response_bytes({"ok": True, "value": 7}),
    ]
    proc = _make_fake_proc(chunks)
    env = _make_env(tmp_path, proc, monkeypatch)
    try:
        assert env.call({"op": "score"})["value"] == 7
    finally:
        env.close()


def test_recv_preserves_multiple_responses_and_partial_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two responses in one push are both returned; split prefix/payload is kept."""
    first = _response_bytes({"ok": True, "n": 1})
    second = _response_bytes({"ok": True, "n": 2})
    chunks = [
        first + b"\t\t\t\t\t\t" + second[:3],
        second[3:12],
        second[12:],
    ]
    proc = _make_fake_proc(chunks)
    env = _make_env(tmp_path, proc, monkeypatch)
    try:
        assert env.call({"op": "a"})["n"] == 1
        assert env.call({"op": "b"})["n"] == 2
    finally:
        env.close()


def test_recv_retains_partial_prefix_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A prefix split across pushes (``@@S`` + ``1 ...``) is reassembled."""
    body = (json.dumps({"ok": True, "value": "split"}) + "\n").encode("utf-8")
    chunks = [b"noise\n@@S", b"1 " + body]
    proc = _make_fake_proc(chunks)
    env = _make_env(tmp_path, proc, monkeypatch)
    try:
        assert env.call({"op": "x"})["value"] == "split"
    finally:
        env.close()


def test_recv_malformed_payload_raises_protocol_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A framed but unparseable payload is a structured protocol error."""
    proc = _make_fake_proc([PROTOCOL_PREFIX.encode() + b"{not json}\n"])
    env = _make_env(tmp_path, proc, monkeypatch)
    try:
        with pytest.raises(WorkerProtocolError, match="malformed JSON"):
            env.call({"op": "x"})
    finally:
        env.close()


def test_native_worker_env_error_response_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A worker ok:false response raises WorkerError."""
    proc = _make_fake_proc([_response_bytes({"ok": False, "error": "boom"})])
    env = _make_env(tmp_path, proc, monkeypatch)
    try:
        with pytest.raises(WorkerError, match="boom"):
            env.call({"op": "step", "action": "Done"})
    finally:
        env.close()


def test_native_worker_env_eof_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Worker exit without a response raises WorkerError."""
    proc = _make_fake_proc(exit_without_response=True)
    env = _make_env(tmp_path, proc, monkeypatch)
    try:
        with pytest.raises(WorkerError, match="exited"):
            env.call({"op": "reset", "goal": {}, "start": {}})
    finally:
        env.close()


def test_recv_times_out_without_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A live worker that never answers raises a structured timeout error."""
    env = _make_child_env(
        tmp_path, monkeypatch, b"Recompute......\n\t\t\t\t\t\t(8 %)\n", timeout=0.75
    )
    try:
        start = time.monotonic()
        with pytest.raises(WorkerTimeoutError, match="Timed out"):
            env.call({"op": "step", "action": "Done"})
        assert time.monotonic() - start < 10.0
    finally:
        env.close()


def test_recv_times_out_on_incomplete_response(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A framed but unterminated response times out and reports it."""
    payload = b"\t\t\t\t\t\t" + PROTOCOL_PREFIX.encode() + b'{"ok": true, "sta'
    env = _make_child_env(tmp_path, monkeypatch, payload, timeout=0.75)
    try:
        # Wait for the reader thread to deliver the partial payload so the
        # timeout fires with a non-empty buffer, exercising the "partial" suffix.
        with env._recv_cond:
            delivered = env._recv_cond.wait_for(
                lambda: PROTOCOL_PREFIX in env._recv_buffer, timeout=10.0
            )
        assert delivered, "partial payload not delivered before recv timeout"
        with pytest.raises(WorkerTimeoutError, match="partial"):
            env.call({"op": "step", "action": "Done"})
    finally:
        env.close()


def test_recv_timeout_terminates_worker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Timeout cleanup kills the worker and stops the stdout reader thread."""
    env = _make_child_env(tmp_path, monkeypatch, b"no protocol here\n", timeout=0.75)
    proc = env._proc
    reader = env._reader
    try:
        with pytest.raises(WorkerTimeoutError):
            env.call({"op": "step", "action": "Done"})
        assert proc.poll() is not None, "worker process still alive after timeout"
        assert reader is not None and not reader.is_alive(), "reader thread still alive"
        with pytest.raises(WorkerError, match="closed"):
            env.send({"op": "step", "action": "Done"})
    finally:
        env.close()


def test_native_worker_env_missing_executable() -> None:
    """A missing freecadcmd raises WorkerError at construction."""
    with pytest.raises(WorkerError, match="not found"):
        NativeWorkerEnv("/nonexistent/freecadcmd", "/tmp", timeout=30.0)


def test_native_worker_env_close_is_idempotent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """close() can be called twice without error."""
    proc = _make_fake_proc([])
    env = _make_env(tmp_path, proc, monkeypatch)
    env.close()
    env.close()  # idempotent


def test_native_worker_env_close_sends_quit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """close() sends a quit request before waiting."""
    written: list[str] = []
    proc = _make_fake_proc([], written=written)
    env = _make_env(tmp_path, proc, monkeypatch)
    env.close()
    assert any("quit" in w for w in written)


def test_native_worker_env_close_kills_on_timeout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """close() kills the process if it does not exit in time."""
    proc = _make_fake_proc([])
    # Make wait() raise TimeoutExpired to simulate a hung worker.
    proc.wait = MagicMock(side_effect=[subprocess.TimeoutExpired("cmd", 10), 0])
    env = _make_env(tmp_path, proc, monkeypatch)
    env.close()
    proc.kill.assert_called()
