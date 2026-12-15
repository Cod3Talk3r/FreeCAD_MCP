"""Windows process tree management using Job Objects.

This module provides utilities for reliable process tree termination on Windows.
It uses Windows Job Objects to ensure that when a parent process is terminated,
all its descendant processes are also terminated.

On non-Windows platforms, this module provides no-op implementations.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from collections import deque
from typing import Any, Optional

if sys.platform == "win32":
    try:
        import win32api
        import win32con
        import win32job
        import win32process
        import win32pipe
        import win32file
        import win32event
        import msvcrt
        _WIN32_AVAILABLE = True
    except ImportError:
        _WIN32_AVAILABLE = False
else:
    _WIN32_AVAILABLE = False


def solver_cancel_signal_name(request_id: Any = None) -> str:
    """Deterministic cooperative-cancel signal filename for one request.

    Request-scoped names (``cancel.<rid>.<digest>.signal``) mean a stale
    signal from an earlier operation can never be mistaken for a cancel
    request against the current one, and the runner never needs to delete
    a signal file whose ownership is ambiguous: a signal bearing this
    operation's request id can only have been written by the bridge on
    behalf of this operation. The digest is taken over the exact original
    request-id string so distinct ids that sanitize to the same readable
    prefix (``req/a`` vs ``req_a``, case-only differences, or an id that
    sanitizes to empty) still map to distinct filenames. Falls back to
    the plain ``cancel.signal`` name when no request id is available
    (direct in-process calls).
    """
    raw = str(request_id or "")
    if not raw.strip():
        return "cancel.signal"
    rid = re.sub(r"[^A-Za-z0-9_.-]", "_", raw.strip()).strip(".")
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    if rid:
        return "cancel.%s.%s.signal" % (rid, digest)
    return "cancel.%s.signal" % digest


class ProcessTreeManager:
    """Manage a process tree using Windows Job Objects.

    A Job Object allows a group of processes to be managed as a unit.
    When the job is terminated, all processes in the job are terminated.
    """

    def __init__(self) -> None:
        self._job_handle: Optional[Any] = None
        self._process_handles: list[Any] = []
        self._active = False
        # Set when terminate() successfully terminates the job. The capture
        # loop in run_with_job_object uses this to distinguish an explicit
        # external cancellation (job terminated by the job owner) from an
        # ordinary nonzero exit while still preserving the exit code.
        self.terminated = False

    def create_job(self, name: Optional[str] = None) -> bool:
        """Create a new Job Object.

        Args:
            name: Optional name for the job object.

        Returns:
            True if job was created successfully, False otherwise.
        """
        if not _WIN32_AVAILABLE:
            return False

        try:
            # Create a job object with default security. pywin32 requires a
            # string name: None raises TypeError ("None is not a valid string
            # in this context"), which the old ``except`` below swallowed so
            # no job was ever created. An empty string creates an unnamed job.
            self._job_handle = win32job.CreateJobObject(None, name or "")
            if self._job_handle is None:
                return False

            # Configure the job to terminate all processes when the last handle is closed
            info = win32job.QueryInformationJobObject(
                self._job_handle, win32job.JobObjectExtendedLimitInformation
            )
            # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE: When the last handle to the job
            # is closed, all processes in the job are terminated.
            info["BasicLimitInformation"]["LimitFlags"] |= (
                win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
            )
            win32job.SetInformationJobObject(
                self._job_handle, win32job.JobObjectExtendedLimitInformation, info
            )

            self._active = True
            return True
        except Exception:
            self._job_handle = None
            self._active = False
            return False

    def assign_process(self, process_handle: Any) -> bool:
        """Assign a process to the job object.

        Args:
            process_handle: Handle to the process to assign.

        Returns:
            True if process was assigned successfully, False otherwise.
        """
        if not self._active or self._job_handle is None:
            return False

        try:
            win32job.AssignProcessToJobObject(self._job_handle, process_handle)
            self._process_handles.append(process_handle)
            return True
        except Exception:
            return False

    def assign_current_process(self) -> bool:
        """Assign the current process to the job object.

        This is useful when the current process should be part of the job tree.
        """
        if not _WIN32_AVAILABLE:
            return False
        try:
            current_process = win32api.GetCurrentProcess()
            return self.assign_process(current_process)
        except Exception:
            return False

    def terminate(self, exit_code: int = 1) -> bool:
        """Terminate all processes in the job object.

        Args:
            exit_code: Exit code to use for termination.

        Returns:
            True if termination was initiated successfully, False otherwise.
        """
        if not self._active or self._job_handle is None:
            return False

        try:
            win32job.TerminateJobObject(self._job_handle, exit_code)
            self.terminated = True
            return True
        except Exception:
            return False

    def close(self) -> None:
        """Close the job handle and clean up.

        If JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE was set, closing the handle
        will terminate all processes in the job.
        """
        if self._job_handle is not None:
            try:
                win32api.CloseHandle(self._job_handle)
            except Exception:
                pass
            self._job_handle = None
        self._process_handles.clear()
        self._active = False

    def __enter__(self) -> "ProcessTreeManager":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


class _BoundedCapture:
    """Bounded head+tail retention for one output stream.

    Fed incrementally while the child runs, so retained memory never exceeds
    ``max_bytes`` retained solver bytes (plus one in-flight chunk) regardless
    of how much the child writes. The first ``max_bytes // 2`` bytes are kept
    verbatim (head); the remainder is a bounded ring of the most recent bytes
    (tail). Middle bytes are counted and discarded as they arrive, so the
    pipe keeps draining and the child never blocks on a full pipe.

    ``max_bytes=None`` retains everything (legacy unbounded behaviour used by
    the FreeCAD bridge itself); solver execution always passes a finite cap.
    """

    def __init__(self, max_bytes: int | None) -> None:
        if max_bytes is not None and max_bytes < 0:
            raise ValueError("max_bytes must be >= 0 or None")
        self.max_bytes = max_bytes
        self.total_bytes = 0
        self._head = bytearray()
        self._tail_chunks: deque[bytes] = deque()
        self._tail_len = 0
        # Streaming completion-token detection (bounded rolling window), so
        # validators can detect solver ERROR text that occurred in bytes
        # discarded from the middle of the retained head+tail window.
        self.error_seen = False
        self.no_error_seen = False
        self._watch_tail = b""
        if max_bytes is None:
            self._head_limit: int | None = None
            self._tail_limit: int | None = None
        else:
            self._head_limit = max_bytes // 2
            self._tail_limit = max_bytes - self._head_limit

    def feed(self, chunk: bytes) -> None:
        if not chunk:
            return
        self.total_bytes += len(chunk)
        # Streaming token detection across chunk boundaries (rolling tail of
        # len("NO ERROR") bytes retains any split token).
        _combined = self._watch_tail + chunk.upper()
        if b"ERROR" in _combined:
            self.error_seen = True
        if b"NO ERROR" in _combined:
            self.no_error_seen = True
        self._watch_tail = _combined[-8:]
        if self.max_bytes is None:
            self._tail_chunks.append(bytes(chunk))
            self._tail_len += len(chunk)
            return
        assert self._head_limit is not None and self._tail_limit is not None
        if len(self._head) < self._head_limit:
            take = min(len(chunk), self._head_limit - len(self._head))
            self._head += chunk[:take]
            chunk = chunk[take:]
            if not chunk:
                return
        # Push the rest into the bounded tail ring, discarding oldest bytes.
        self._tail_chunks.append(bytes(chunk))
        self._tail_len += len(chunk)
        while self._tail_len > self._tail_limit and self._tail_chunks:
            excess = self._tail_len - self._tail_limit
            first = self._tail_chunks[0]
            if len(first) <= excess:
                self._tail_chunks.popleft()
                self._tail_len -= len(first)
            else:
                self._tail_chunks[0] = first[excess:]
                self._tail_len -= excess

    @property
    def retained_bytes(self) -> int:
        return len(self._head) + self._tail_len

    @property
    def head_bytes(self) -> int:
        if self.max_bytes is None:
            return self.retained_bytes
        return len(self._head)

    @property
    def truncated(self) -> bool:
        return self.total_bytes > self.retained_bytes

    def to_bytes(self) -> bytes:
        return bytes(self._head) + b"".join(self._tail_chunks)

    def meta(self) -> dict[str, Any]:
        return {
            "total_bytes": self.total_bytes,
            "retained_bytes": self.retained_bytes,
            "head_bytes": self.head_bytes,
            "truncated": self.truncated,
            "error_seen": self.error_seen,
            "no_error_seen": self.no_error_seen,
        }


def _attach_solver_capture(
    obj: Any,
    capture: dict[str, Any],
    raw_stdout: bytes | None = None,
    raw_stderr: bytes | None = None,
) -> None:
    """Best-effort attachment of bounded-capture metadata to a result object.

    ``CompletedProcess`` and ``TimeoutExpired`` instances accept arbitrary
    attributes; if a future Python forbids it, capture still works and only
    the metadata is lost. Raw retained bytes are attached separately
    (``solver_capture_bytes``) so log publication stays byte-accurate even
    when the decoded text form lossily replaced invalid UTF-8.
    """
    try:
        obj.solver_capture = capture
    except Exception:
        pass
    if raw_stdout is not None or raw_stderr is not None:
        try:
            obj.solver_capture_bytes = {
                "stdout": raw_stdout if raw_stdout is not None else b"",
                "stderr": raw_stderr if raw_stderr is not None else b"",
            }
        except Exception:
            pass


def _drain_pipe_into(handle: Any, acc: _BoundedCapture) -> None:
    """Read all currently available pipe chunks into ``acc`` (bounded)."""
    if not handle:
        return
    try:
        # NOTE: ``handle`` is a raw Win32 pipe handle, not a CRT fd;
        # msvcrt.get_osfhandle() must not be used to validate it (the old
        # _read_pipe check always failed here, so captured output was empty).
        import win32pipe

        try:
            # pywin32 returns (peeked_data, bytes_available, bytes_left);
            # the available count is element 1 (the pre-MB-4 code unpacked
            # element 0 — always b"" — so nothing was ever captured).
            _peeked, bytes_avail, _left = win32pipe.PeekNamedPipe(handle, 0)
        except Exception:
            return
        # Read only the peeked snapshot: a blocking ReadFile past the
        # available bytes would park here until the child exits/EOF, which
        # would defeat timeout checks and exit detection in the caller loop.
        remaining = int(bytes_avail or 0)
        while remaining > 0:
            try:
                chunk = win32file.ReadFile(handle, min(4096, remaining), None)
            except Exception:
                break
            if not chunk[1]:
                break
            acc.feed(chunk[1])
            remaining -= len(chunk[1])
    except Exception:
        return


def _run_bounded_fallback(
    cmd: Any,
    *,
    cwd: str | None,
    timeout: float | None,
    text: bool,
    encoding: str,
    errors: str,
    env: dict[str, str] | None,
    max_output_bytes: int,
    pid_callback: Any = None,
    cancel_signal_path: Any = None,
) -> "subprocess.CompletedProcess[str]":
    """Bounded-capture fallback when the Windows Job Object path is unavailable.

    Reader threads feed each pipe into a :class:`_BoundedCapture` as data
    arrives, so memory stays bounded even if the child writes indefinitely.
    On timeout the child is killed, both readers are drained/joined, and a
    ``TimeoutExpired`` carrying the bounded retained output (plus capture
    metadata) is raised.
    """
    import subprocess
    import threading

    stdout_acc = _BoundedCapture(max_output_bytes)
    stderr_acc = _BoundedCapture(max_output_bytes)
    proc = subprocess.Popen(
        cmd,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=False,
    )
    if pid_callback is not None:
        try:
            pid_callback(proc.pid)
        except Exception:
            pass

    def _reader(stream: Any, acc: _BoundedCapture) -> None:
        try:
            while True:
                chunk = stream.read1(8192) if hasattr(stream, "read1") else stream.read(8192)
                if not chunk:
                    break
                acc.feed(chunk)
        except Exception:
            return

    threads = [
        threading.Thread(target=_reader, args=(proc.stdout, stdout_acc), daemon=True),
        threading.Thread(target=_reader, args=(proc.stderr, stderr_acc), daemon=True),
    ]
    for t in threads:
        t.start()

    def _decode(data: bytes) -> Any:
        return data.decode(encoding, errors=errors) if text else data

    # Poll-based wait so a cooperative cancel signal (written by the bridge
    # outside this process tree) can terminate the child while this capturing
    # parent survives to drain bounded output and finalize logs.
    timed_out = False
    cancelled = False
    import time as _time

    deadline = None if timeout is None else _time.monotonic() + timeout
    while True:
        if proc.poll() is not None:
            break
        if cancel_signal_path and os.path.exists(str(cancel_signal_path)):
            cancelled = True
            try:
                proc.kill()
            except Exception:
                pass
            break
        if deadline is not None and _time.monotonic() >= deadline:
            timed_out = True
            try:
                proc.kill()
            except Exception:
                pass
            break
        _time.sleep(0.02)
    try:
        proc.wait(timeout=10)
    except Exception:
        pass
    for t in threads:
        t.join(timeout=10)

    if timed_out:
        exc = subprocess.TimeoutExpired(
            cmd=cmd,
            timeout=timeout or 0,
            output=_decode(stdout_acc.to_bytes()),
            stderr=_decode(stderr_acc.to_bytes()),
        )
        _attach_solver_capture(
            exc,
            {"stdout": stdout_acc.meta(), "stderr": stderr_acc.meta(), "outcome": "timeout"},
            stdout_acc.to_bytes(), stderr_acc.to_bytes(),
        )
        raise exc

    result = subprocess.CompletedProcess(
        args=cmd,
        returncode=proc.returncode if proc.returncode is not None else 1,
        stdout=_decode(stdout_acc.to_bytes()),
        stderr=_decode(stderr_acc.to_bytes()),
    )
    if cancelled:
        _outcome = "cancelled"
    elif result.returncode == 0:
        _outcome = "success"
    else:
        _outcome = "failed"
    _attach_solver_capture(
        result,
        {
            "stdout": stdout_acc.meta(),
            "stderr": stderr_acc.meta(),
            "outcome": _outcome,
        },
        stdout_acc.to_bytes(), stderr_acc.to_bytes(),
    )
    return result


def run_with_job_object(
    cmd: list[str],
    cwd: str | None = None,
    timeout: float | None = None,
    capture_output: bool = True,
    text: bool = True,
    encoding: str = "utf-8",
    errors: str = "replace",
    env: dict[str, str] | None = None,
    pid_callback: Any = None,
    job_callback: Any = None,
    max_output_bytes: int | None = None,
    cancel_signal_path: Any = None,
) -> "subprocess.CompletedProcess[str]":
    """Run a command with Job Object process tree management on Windows.

    This function creates a Job Object, assigns the spawned process to it,
    and ensures that on timeout or cancellation, the entire process tree is terminated.

    Args:
        cmd: Command to execute.
        cwd: Working directory.
        timeout: Timeout in seconds.
        capture_output: Whether to capture stdout/stderr.
        text: Whether to return text output.
        encoding: Text encoding.
        errors: Error handling for encoding.
        max_output_bytes: When finite, stdout/stderr are retained bounded to
            this many bytes per stream (first half + last half) enforced
            during capture; the returned output is the head+tail concatenation
            and a ``solver_capture`` metadata dict (per-stream total/retained/
            head/truncated plus ``outcome``) is attached to the result (or to
            the ``TimeoutExpired`` on timeout). ``None`` retains everything
            (legacy behaviour, used by the FreeCAD bridge itself).

    Returns:
        CompletedProcess with stdout, stderr, returncode.

    Raises:
        subprocess.TimeoutExpired: If the process times out.
    """
    import subprocess
    import io

    if not _WIN32_AVAILABLE:
        if max_output_bytes is None or not capture_output:
            # Legacy unbounded fallback (bridge path / no capture requested).
            return subprocess.run(
                cmd,
                cwd=cwd,
                timeout=timeout,
                capture_output=capture_output,
                text=text,
                encoding=encoding,
                errors=errors,
                check=False,
            )
        return _run_bounded_fallback(
            cmd,
            cwd=cwd,
            timeout=timeout,
            text=text,
            encoding=encoding,
            errors=errors,
            env=env,
            max_output_bytes=max_output_bytes,
            pid_callback=pid_callback,
            cancel_signal_path=cancel_signal_path,
        )

    # On Windows, use Job Object for process tree management
    # Use win32process.CreateProcess to get the thread handle for suspended processes
    
    # Build command line
    if isinstance(cmd, list):
        cmdline = subprocess.list2cmdline(cmd)
    else:
        cmdline = cmd

    # Set up startup info
    startupinfo = win32process.STARTUPINFO()
    startupinfo.dwFlags |= win32con.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = win32con.SW_HIDE
    
    # Set up pipes for stdout/stderr if capturing
    stdout_handle = None
    stderr_handle = None
    if capture_output:
        # Create pipes for stdout/stderr. The write ends must be explicitly
        # inheritable or the suspended child receives invalid standard
        # handles (writes silently lost / child exits nonzero) — verified
        # live: python child `print` produced rc=0 with empty capture and
        # `os.write(1, ...)` failed outright before this was set.
        stdout_read, stdout_write = win32pipe.CreatePipe(None, 0)
        stderr_read, stderr_write = win32pipe.CreatePipe(None, 0)
        for _write_handle in (stdout_write, stderr_write):
            try:
                win32api.SetHandleInformation(
                    _write_handle, win32con.HANDLE_FLAG_INHERIT, win32con.HANDLE_FLAG_INHERIT
                )
            except Exception:
                pass
        startupinfo.hStdOutput = stdout_write
        startupinfo.hStdError = stderr_write
        startupinfo.dwFlags |= win32con.STARTF_USESTDHANDLES

    # Create process suspended
    creation_flags = win32con.CREATE_NO_WINDOW | win32con.CREATE_SUSPENDED | win32con.CREATE_UNICODE_ENVIRONMENT

    try:
        # Create the process
        process_info = win32process.CreateProcess(
            None,  # Application name (use cmdline)
            cmdline,
            None,  # Process attributes
            None,  # Thread attributes
            True,  # Inherit handles (for pipes)
            creation_flags,
            None if env is None else env,
            cwd,
            startupinfo,
        )
    except Exception as e:
        # Clean up pipes on failure
        if capture_output:
            for h in [stdout_read, stdout_write, stderr_read, stderr_write]:
                if h:
                    try:
                        win32api.CloseHandle(h)
                    except Exception:
                        pass
        raise subprocess.SubprocessError(f"Failed to create process: {e}") from e

    process_handle, thread_handle, process_id, thread_id = process_info

    if pid_callback is not None:
        try:
            pid_callback(process_id)
        except Exception:
            pass

    # Create job object and assign the process. Fail closed: on the managed
    # Windows path the suspended child must never resume without Job Object
    # containment, otherwise timeout/cancel cannot reach its descendants
    # (the pre-MB-3 behaviour, where a silently failed create_job left every
    # child unmanaged). Terminate the still-suspended child through its
    # original process handle, release resources, and surface the failure.
    job = ProcessTreeManager()
    job_created = job.create_job()
    assigned = bool(job_created and job.assign_process(process_handle))
    if not assigned:
        # Terminate the suspended child through its original process handle
        # and CONFIRM it signalled before releasing handles. job.close()
        # cannot be relied on here: assignment failed, so the child is not
        # in the job and KILL_ON_JOB_CLOSE does not apply to it. Any
        # termination/wait failure is surfaced distinctly in the message.
        cleanup_detail = ""
        try:
            if not win32process.TerminateProcess(process_handle, 1):
                cleanup_detail = "TerminateProcess returned failure"
            else:
                wait_result = win32event.WaitForSingleObject(process_handle, 5000)
                if wait_result != win32con.WAIT_OBJECT_0:
                    cleanup_detail = f"post-termination wait not signalled (result={wait_result})"
        except Exception as cleanup_exc:  # noqa: BLE001 - reported in message below
            cleanup_detail = f"{type(cleanup_exc).__name__}: {cleanup_exc}"
        try:
            win32api.CloseHandle(thread_handle)
            win32api.CloseHandle(process_handle)
            job.close()
            if capture_output:
                for h in [stdout_read, stdout_write, stderr_read, stderr_write]:
                    if h:
                        try:
                            win32api.CloseHandle(h)
                        except Exception:
                            pass
        finally:
            message = (
                "Failed to assign child process to a Windows Job Object; "
                "refusing to run it unmanaged (process tree containment unavailable)."
            )
            if cleanup_detail:
                message += (
                    f" WARNING: suspended child cleanup may have failed ({cleanup_detail}); "
                    "the child was NOT resumed and may still exist suspended."
                )
            else:
                message += " Suspended child terminated and confirmed signalled."
            raise subprocess.SubprocessError(message)
    if job_callback is not None:
        # Expose the owning job (before the thread resumes) so callers such
        # as FreeCadBridge.cancel_operation can terminate the actual job the
        # child and its descendants belong to, instead of fabricating a
        # second job for a process already assigned to this one.
        try:
            job_callback(job)
        except Exception:
            pass

    # Resume the main thread
    try:
        win32process.ResumeThread(thread_handle)
    except Exception:
        win32api.CloseHandle(thread_handle)
        win32api.CloseHandle(process_handle)
        job.close()
        if capture_output:
            for h in [stdout_read, stdout_write, stderr_read, stderr_write]:
                if h:
                    try:
                        win32api.CloseHandle(h)
                    except Exception:
                        pass
        raise

    # Close thread handle (we don't need it anymore)
    win32api.CloseHandle(thread_handle)

    # Close write ends of pipes (we only read)
    if capture_output:
        for h in [stdout_write, stderr_write]:
            if h:
                try:
                    win32api.CloseHandle(h)
                except Exception:
                    pass

    # Read output from pipes into bounded head+tail accumulators. With a
    # finite max_output_bytes the retained memory is capped during capture
    # (middle bytes are counted/discarded as they arrive); with None every
    # byte is retained (legacy bridge behaviour).
    stdout_acc = _BoundedCapture(max_output_bytes)
    stderr_acc = _BoundedCapture(max_output_bytes)
    if capture_output:
        # Read stdout/stderr in a loop until process exits or timeout
        import time
        start_time = time.time()
        while True:
            # Check if process has exited
            exit_code = win32process.GetExitCodeProcess(process_handle)
            if exit_code != win32con.STILL_ACTIVE:
                break

            # Cooperative cancellation: the bridge (outside this job) wrote
            # a signal file. Terminate the solver job now; this capturing
            # parent survives, drains bounded output below, and the caller
            # finalizes logs/provenance as outcome="cancelled". If the
            # caller never finalizes, the bridge hard-terminates the outer
            # job after its grace window (MB-3 guarantee retained).
            if cancel_signal_path and os.path.exists(str(cancel_signal_path)):
                job.terminate()
                time.sleep(0.3)
                break

            # Check timeout
            if timeout is not None and (time.time() - start_time) > timeout:
                # Timeout - terminate job, then release job/process/pipe
                # handles before raising (previously leaked: the raise
                # bypassed CloseHandle/job.close() entirely).
                job.terminate()
                # Wait a bit for termination
                time.sleep(0.5)
                exit_code = win32process.GetExitCodeProcess(process_handle)
                # Read any remaining output (bounded)
                _drain_pipe_into(stdout_read, stdout_acc)
                _drain_pipe_into(stderr_read, stderr_acc)
                job.close()
                win32api.CloseHandle(process_handle)
                for h in [stdout_read, stderr_read]:
                    if h:
                        try:
                            win32api.CloseHandle(h)
                        except Exception:
                            pass
                stdout_data = stdout_acc.to_bytes()
                stderr_data = stderr_acc.to_bytes()
                timeout_exc = subprocess.TimeoutExpired(
                    cmd=cmd,
                    timeout=timeout or 0,
                    output=stdout_data.decode(encoding, errors=errors) if text else stdout_data,
                    stderr=stderr_data.decode(encoding, errors=errors) if text else stderr_data,
                )
                _attach_solver_capture(
                    timeout_exc,
                    {
                        "stdout": stdout_acc.meta(),
                        "stderr": stderr_acc.meta(),
                        "outcome": "timeout",
                    },
                    stdout_data, stderr_data,
                )
                raise timeout_exc

            # Read available data (bounded, drains the pipes)
            _drain_pipe_into(stdout_read, stdout_acc)
            _drain_pipe_into(stderr_read, stderr_acc)

            time.sleep(0.01)

        # Read any remaining data
        _drain_pipe_into(stdout_read, stdout_acc)
        _drain_pipe_into(stderr_read, stderr_acc)

        # Cooperative-cancel break may leave exit_code at STILL_ACTIVE;
        # refresh it now that the terminated child has exited.
        if exit_code == win32con.STILL_ACTIVE:
            for _ in range(100):
                exit_code = win32process.GetExitCodeProcess(process_handle)
                if exit_code != win32con.STILL_ACTIVE:
                    break
                time.sleep(0.02)
            _drain_pipe_into(stdout_read, stdout_acc)
            _drain_pipe_into(stderr_read, stderr_acc)

        # Close read handles
        for h in [stdout_read, stderr_read]:
            if h:
                try:
                    win32api.CloseHandle(h)
                except Exception:
                    pass
    else:
        # Wait for process to exit without capturing output
        win32event.WaitForSingleObject(process_handle, int((timeout or 0) * 1000) if timeout else win32event.INFINITE)
        exit_code = win32process.GetExitCodeProcess(process_handle)

    # Remember external job termination before close() clears job state:
    # an owner-initiated terminate (cancellation) that ended the child with a
    # nonzero code is reported as outcome="cancelled" (exit code preserved).
    job_terminated_externally = bool(getattr(job, "terminated", False))

    # Close process handle
    win32api.CloseHandle(process_handle)
    job.close()

    stdout_data = stdout_acc.to_bytes() if capture_output else b""
    stderr_data = stderr_acc.to_bytes() if capture_output else b""

    # Decode output if text mode
    if text:
        stdout_str = stdout_data.decode(encoding, errors=errors) if stdout_data else ""
        stderr_str = stderr_data.decode(encoding, errors=errors) if stderr_data else ""
    else:
        stdout_str = stdout_data
        stderr_str = stderr_data

    result = subprocess.CompletedProcess(
        args=cmd,
        returncode=exit_code,
        stdout=stdout_str,
        stderr=stderr_str,
    )
    if capture_output:
        if exit_code == 0:
            outcome = "success"
        elif job_terminated_externally:
            outcome = "cancelled"
        else:
            outcome = "failed"
        _attach_solver_capture(
            result,
            {
                "stdout": stdout_acc.meta(),
                "stderr": stderr_acc.meta(),
                "outcome": outcome,
            },
            stdout_data, stderr_data,
        )
    return result


def _read_pipe(handle: Any) -> bytes:
    """Read all available data from a pipe handle."""
    if not handle:
        return b""
    try:
        # Check if there's data available
        import msvcrt
        if not msvcrt.get_osfhandle(handle):
            return b""
        # Peek at the pipe to see if there's data
        import win32pipe
        try:
            bytes_avail, _, _ = win32pipe.PeekNamedPipe(handle, 0)
            if bytes_avail == 0:
                return b""
        except Exception:
            pass
        
        # Read available data
        data = b""
        while True:
            try:
                chunk = win32file.ReadFile(handle, 4096, None)
                if not chunk[1]:
                    break
                data += chunk[1]
            except Exception:
                break
        return data
    except Exception:
        return b""


def terminate_process_tree(pid: int, exit_code: int = 1) -> bool:
    """Terminate a process and all its descendants using a Job Object.

    This function creates a temporary job object, assigns the target process
    and its descendants to it, and terminates the job.

    Args:
        pid: Process ID to terminate.
        exit_code: Exit code to use.

    Returns:
        True if termination was initiated, False otherwise.
    """
    if not _WIN32_AVAILABLE:
        return False

    try:
        # Open the target process. AssignProcessToJobObject requires
        # PROCESS_SET_QUOTA | PROCESS_TERMINATE on the handle; without
        # SET_QUOTA the assignment always failed and nothing terminated.
        process_handle = win32api.OpenProcess(
            win32con.PROCESS_TERMINATE
            | win32con.PROCESS_SET_QUOTA
            | win32con.PROCESS_QUERY_LIMITED_INFORMATION,
            False,
            pid,
        )

        job = ProcessTreeManager()
        try:
            if not job.create_job():
                return False
            if not job.assign_process(process_handle):
                return False
            if not job.terminate(exit_code):
                return False
            # Give it a moment to terminate
            import time

            time.sleep(0.1)
            return True
        finally:
            job.close()
            win32api.CloseHandle(process_handle)
    except Exception:
        pass
    return False


def is_windows() -> bool:
    """Check if running on Windows."""
    return sys.platform == "win32"


def win32_available() -> bool:
    """Check if pywin32 is available."""
    return _WIN32_AVAILABLE