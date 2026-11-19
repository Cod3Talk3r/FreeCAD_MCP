"""Torch-side native worker environment adapter (Windows/freecadcmd compatible).

This module provides :class:`NativeWorkerEnv`, a thin replacement for Taiga's
:class:`freecad_s1.runtime.client.FreeCADEnv` that launches the *native*
``freecad_s1.runtime.worker.Worker.serve()`` JSON-RPC loop through
``freecadcmd.exe -c`` instead of ``python -m``.

Why this adapter exists
-----------------------
The upstream :class:`FreeCADEnv` spawns the worker with
``[freecad_python, "-m", "freecad_s1.runtime.worker"]``.  On Windows this is
impossible:

* ``freecadcmd.exe`` does not accept ``-m`` (``unrecognised option '-m'``).
* The Taiga virtualenv's ``python.exe`` cannot ``import FreeCAD``.

The *protocol* (JSON-RPC over stdin, ``@@S1 ``-prefixed responses on stdout)
is reused verbatim from the native :class:`Worker.serve()`.  Only the process
launcher differs.  This keeps the native ``Policy`` / ``run_episodes`` /
``Worker`` / ``HeadlessSession`` / action catalogue / executors 100% native.

The parent MCP process never imports ``freecad_s1`` or ``torch``; this module is
imported only inside the torch child interpreter (``taiga_python`` running
``integrations/taiga/runner.py``).
"""

from __future__ import annotations

import codecs
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

__all__ = [
    "NativeWorkerEnv",
    "WorkerError",
    "WorkerProtocolError",
    "WorkerTimeoutError",
    "PROTOCOL_PREFIX",
]

#: Marker that prefixes every worker response line on stdout (matches
#: ``freecad_s1.runtime.fcenv.PROTOCOL_PREFIX``).
PROTOCOL_PREFIX = "@@S1 "

#: Seconds to wait for a graceful ``quit`` before killing the worker.
_CLOSE_TIMEOUT = 10.0

#: Chunk size for the stdout reader thread.
_READ_CHUNK = 65536

#: Upper bound on a single undelimited response; larger pushes are a protocol
#: violation rather than normal progress noise.
_MAX_RESPONSE_CHARS = 8 * 1024 * 1024


class WorkerError(RuntimeError):
    """Raised when the native FreeCAD worker reports a failure or exits."""


class WorkerTimeoutError(WorkerError):
    """Raised when no complete worker response arrives within the timeout."""


class WorkerProtocolError(WorkerError):
    """Raised when stdout framing cannot be parsed as a worker response."""


def _partial_prefix_len(text: str) -> int:
    """Length of the longest suffix of ``text`` that starts a protocol prefix.

    Used to keep a fragment such as ``"@@S"`` when the rest of the prefix has
    not arrived yet, so noise can be discarded without losing a response.
    """
    limit = min(len(text), len(PROTOCOL_PREFIX) - 1)
    for size in range(limit, 0, -1):
        if PROTOCOL_PREFIX.startswith(text[-size:]):
            return size
    return 0


class NativeWorkerEnv:
    """One FreeCAD worker process driven over JSON-RPC via ``freecadcmd -c``.

    Implements the same ``send`` / ``recv`` / ``call`` / ``close`` surface as
    upstream :class:`freecad_s1.runtime.client.FreeCADEnv`, plus the
    :class:`VecEnv`-shaped ``reset`` / ``step`` / ``score`` helpers that
    :func:`freecad_s1.rollout.run_episodes` invokes.  This lets the native
    episode loop run unchanged.

    Args:
        freecad_executable: Path to ``freecadcmd`` / ``FreeCADCmd``.
        taiga_source: Repository root containing ``freecad_s1`` (prepended to
            ``sys.path`` inside the child).
        timeout: Per-``recv`` timeout in seconds (guards against a hung worker).
    """

    def __init__(
        self,
        freecad_executable: str,
        taiga_source: str,
        *,
        timeout: float = 120.0,
    ) -> None:
        self._freecad_executable = str(freecad_executable)
        self._taiga_source = str(taiga_source)
        self._timeout = float(timeout)
        if self._timeout <= 0:
            raise ValueError("NativeWorkerEnv timeout must be positive.")

        if not Path(self._freecad_executable).is_file():
            raise WorkerError(
                f"FreeCAD executable not found: {self._freecad_executable}"
            )

        # Build the -c payload: prepend taiga_source to sys.path, then run the
        # native worker's serve() loop.  We call runpy.run_path on worker.py's
        # __main__ block so the native Worker.serve() runs exactly as upstream
        # intends, but under freecadcmd -c (which lacks -m).
        worker_code = (
            "import sys; "
            f"sys.path.insert(0, {self._taiga_source!r}); "
            "import runpy; "
            "runpy.run_module("
            "'freecad_s1.runtime.worker', run_name='__main__')"
        )

        env = dict(os.environ)
        env["PYTHONUNBUFFERED"] = "1"

        self._proc = subprocess.Popen(  # noqa: S603 - explicit argv, no shell
            [
                self._freecad_executable,
                "-c",
                worker_code,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            env=env,
            text=True,
            bufsize=1,
            encoding="utf-8",
            errors="replace",
        )
        self._closed = False
        self._closing = False
        self._lock = threading.Lock()

        # Receive side: a daemon reader thread drains stdout into a persistent
        # text buffer so that recv() can enforce a timeout without relying on
        # selectable (POSIX-only) pipes.  FreeCAD's own progress output goes to
        # the same pipe, so framing is resolved here, not by the reader.
        self._recv_cond = threading.Condition()
        self._recv_buffer = ""
        self._recv_error: WorkerError | None = None
        self._reader = threading.Thread(
            target=self._reader_main,
            name="NativeWorkerEnv-stdout",
            daemon=True,
        )
        self._reader.start()

    # ------------------------------------------------------------------
    # Low-level send/recv/call (mirrors FreeCADEnv)
    # ------------------------------------------------------------------

    def _reader_main(self) -> None:
        """Drain worker stdout into ``_recv_buffer`` until EOF.

        Reads raw bytes through the pipe's binary buffer so that partial lines
        arrive immediately on Windows as well; decoding is incremental so a
        response split across reads is reassembled byte-exactly.
        """
        stream = self._proc.stdout
        if stream is None:
            with self._recv_cond:
                self._recv_error = WorkerError("Worker stdout is not available.")
                self._recv_cond.notify_all()
            return
        raw: Any = getattr(stream, "buffer", None) or stream
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                read1 = getattr(raw, "read1", None)
                chunk = read1(_READ_CHUNK) if read1 is not None else raw.read(1)
                if not chunk:
                    break
                if not isinstance(chunk, (bytes, str)):
                    break
                text = decoder.decode(chunk) if isinstance(chunk, bytes) else chunk
                if text:
                    with self._recv_cond:
                        self._recv_buffer += text
                        self._recv_cond.notify_all()
        except (OSError, ValueError):
            pass
        finally:
            tail = ""
            try:
                tail = decoder.decode(b"", True)
            except (UnicodeDecodeError, ValueError):
                tail = ""
            with self._recv_cond:
                if tail:
                    self._recv_buffer += tail
                if self._recv_error is None and not self._closing:
                    code = self._proc.poll()
                    pending = bool(self._recv_buffer)
                    self._recv_error = WorkerError(
                        f"FreeCAD worker exited (code {code})"
                        + (" with a partial response pending" if pending else "")
                    )
                self._recv_cond.notify_all()

    @staticmethod
    def _parse_response(payload: str) -> dict:
        """Parse one response payload; raise structured errors on failure."""
        try:
            resp = json.loads(payload)
        except ValueError as exc:
            raise WorkerProtocolError(
                f"Worker returned malformed JSON: {exc}"
            ) from exc
        if not isinstance(resp, dict):
            raise WorkerProtocolError(
                f"Worker response is not a JSON object: {type(resp).__name__}"
            )
        if not resp.get("ok"):
            raise WorkerError(str(resp.get("error", "unknown worker error")))
        return resp

    def _pop_response_locked(self) -> dict | None:
        """Extract one response from the buffer, or ``None`` if incomplete.

        The prefix may appear anywhere in the buffered text: FreeCAD's
        recompute progress can leave an unterminated fragment such as
        ``"\\t\\t\\t\\t\\t\\t"`` on the line where a response is appended.  Text
        before the prefix is noise and is discarded; text after it is parsed
        only once the terminating newline written by the worker is present.
        """
        buf = self._recv_buffer
        if not buf:
            return None
        idx = buf.find(PROTOCOL_PREFIX)
        if idx < 0:
            keep = _partial_prefix_len(buf)
            self._recv_buffer = buf[len(buf) - keep:] if keep else ""
            return None
        start = idx + len(PROTOCOL_PREFIX)
        end = buf.find("\n", start)
        if end < 0:
            pending = buf[idx:]
            if len(pending) > _MAX_RESPONSE_CHARS:
                self._recv_buffer = ""
                raise WorkerProtocolError(
                    "Worker response exceeded "
                    f"{_MAX_RESPONSE_CHARS} characters without a newline"
                )
            self._recv_buffer = pending
            return None
        payload = buf[start:end]
        self._recv_buffer = buf[end + 1:]
        return self._parse_response(payload)

    def send(self, req: dict) -> None:
        """Write one JSON request line to the worker's stdin."""
        if self._closed:
            raise WorkerError("NativeWorkerEnv is closed.")
        if self._proc.stdin is None:
            raise WorkerError("Worker stdin is not available.")
        self._proc.stdin.write(json.dumps(req) + "\n")
        self._proc.stdin.flush()

    def recv(self) -> dict:
        """Read the next ``@@S1``-prefixed response from stdout.

        FreeCAD prints recompute progress and other noise to stdout, sometimes
        without a trailing newline, so the protocol prefix is located anywhere
        in the buffered stream rather than only at a line start.  Waiting is
        bounded by the configured timeout; on expiry the worker is terminated
        and :class:`WorkerTimeoutError` is raised.
        """
        if self._proc.stdout is None:
            raise WorkerError("Worker stdout is not available.")
        deadline = time.monotonic() + self._timeout
        with self._recv_cond:
            while True:
                resp = self._pop_response_locked()
                if resp is not None:
                    return resp
                if self._recv_error is not None:
                    raise self._recv_error
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    pending = bool(self._recv_buffer)
                    code = self._proc.poll()
                    break
                self._recv_cond.wait(remaining)
        # Timeout: never leave the worker or its reader thread running.
        self._terminate()
        if code is not None:
            raise WorkerError(f"FreeCAD worker exited (code {code})")
        raise WorkerTimeoutError(
            f"Timed out after {self._timeout:g}s waiting for a worker response"
            + (" (a partial @@S1 response is pending)" if pending else "")
        )

    def call(self, req: dict) -> dict:
        """Send one request and return the response."""
        with self._lock:
            self.send(req)
            return self.recv()

    # ------------------------------------------------------------------
    # VecEnv-shaped helpers used by run_episodes
    # ------------------------------------------------------------------

    def reset(self, spec: dict) -> dict:
        """Send a reset spec (goal+start or level+seed) and return the response.

        ``spec`` is a single reset request dict; it is merged into the worker's
        ``{"op": "reset", **spec}`` message by the native worker.
        """
        return self.call({"op": "reset", **spec})

    def step(self, action: str, reward: bool = False) -> dict:
        """Execute one action and return ``{info, state, actions, expert, ...}``."""
        return self.call({"op": "step", "action": action, "reward": reward})

    def score(self) -> dict:
        """Score the current solid against the episode target."""
        return self.call({"op": "score"})

    def save(self, fcstd_path: str) -> dict:
        """Save the current document to ``fcstd_path`` via the native worker.

        Reuses the native ``Worker.handle`` ``save`` op
        (``freecad_s1.runtime.worker.Worker.handle``), which calls
        ``s.doc.saveAs(req["fcstd"])``.  This is the *only* save mechanism;
        no custom FreeCAD save logic is implemented here.

        Args:
            fcstd_path: Absolute path to the destination ``.fcstd`` file.

        Returns:
            The worker response (contains ``fcstd`` on success).

        Raises:
            WorkerError: If the worker reports a failure or exits.
        """
        return self.call({"op": "save", "fcstd": str(fcstd_path)})

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def _join_reader(self) -> None:
        """Join the stdout reader thread, bounded so close never hangs."""
        reader = self._reader
        if reader is None or reader is threading.current_thread():
            return
        if reader.is_alive():
            reader.join(timeout=_CLOSE_TIMEOUT)

    def _close_streams(self) -> None:
        """Close the worker pipes quietly (reader thread already finished)."""
        for stream in (self._proc.stdin, self._proc.stdout):
            try:
                if stream is not None and not stream.closed:
                    stream.close()
            except (OSError, ValueError):
                pass

    def _terminate(self) -> None:
        """Kill the worker and release its pipes and reader thread."""
        self._closing = True
        self._closed = True
        proc = self._proc
        try:
            if proc.stdin is not None and not proc.stdin.closed:
                proc.stdin.close()
        except (OSError, ValueError):
            pass
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=_CLOSE_TIMEOUT)
        except Exception:
            pass
        self._join_reader()
        self._close_streams()

    def close(self) -> None:
        """Send ``quit`` and wait, then kill if it does not exit in time."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._closing = True
        try:
            if self._proc.poll() is None:
                try:
                    if self._proc.stdin is not None and not self._proc.stdin.closed:
                        self._proc.stdin.write(json.dumps({"op": "quit"}) + "\n")
                        self._proc.stdin.flush()
                    self._proc.wait(timeout=_CLOSE_TIMEOUT)
                except Exception:
                    self._proc.kill()
                    try:
                        self._proc.wait(timeout=_CLOSE_TIMEOUT)
                    except Exception:
                        pass
        finally:
            self._join_reader()
            self._close_streams()

    def __enter__(self) -> "NativeWorkerEnv":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()