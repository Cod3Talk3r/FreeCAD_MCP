"""Parent-side FreeCAD bridge.

Launches the FreeCAD console executable with :mod:`freecad_bridge.runner` and
exchanges a single JSON request/response envelope per operation. This is:

* **local only** - a child process on this machine; no sockets, no network;
* **explicit** - only the fixed operations in ``runner.OPERATIONS`` can run;
* **bounded** - every operation has a timeout, and the child is killed on expiry.

The parent process never imports ``FreeCAD`` or ``Part``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from freecad_mcp.pathing import for_target, is_windows_path, to_windows

from .discovery import find_freecad_executable
from .errors import (
    FreeCadExecutionError,
    FreeCadNotFoundError,
    FreeCadOperationError,
    FreeCadResponseError,
    FreeCadTimeoutError,
    resolve_error_code,
)
from .process_tree import run_with_job_object, solver_cancel_signal_name, win32_available
from .runner import OP_GET_VERSION, OP_PING
from .workspace import DEFAULT_WORKSPACE, WORKSPACE_ENV

#: Trim captured streams before embedding them in error messages.
_STREAM_TAIL = 4000

#: Maximum number of keys in bounded diagnostic details.
_DETAIL_MAX_KEYS = 8

#: Maximum characters for string values in bounded diagnostic details.
_DETAIL_MAX_VALUE_LEN = 200

#: Operations whose runner executes an external solver subprocess with
#: bounded capture (Gmsh/CalculiX). Cancellation of these ops first tries
#: the cooperative path: the bridge writes ``cancel.signal`` into the
#: analysis directory, the runner's solver capture polls it, terminates
#: only the solver job, and finalizes bounded logs + provenance before the
#: FreeCAD child exits. All other ops (and solver ops without usable
#: workspace/document params) keep the MB-3 hard process-tree termination.
_COOPERATIVE_CANCEL_OPS = frozenset({"fem_mesh", "fem_solve", "thermal_solve"})


def default_runner_path() -> Path:
    """Absolute path to the FreeCAD-side runner script shipped in this package."""
    return Path(__file__).with_name("runner.py")


class FreeCadBridge:
    """Run explicit operations in a FreeCAD child process."""

    # Class-level registry of running operations for cancellation support
    _running_operations: dict[str, dict[str, Any]] = {}
    _registry_lock = threading.Lock()

    # Bounded grace window for cooperative solver cancellation: after the
    # cancel signal is written, wait at most this long for the runner to
    # finalize (publish logs, update record) and the operation to
    # unregister before falling back to hard process-tree termination.
    _cooperative_cancel_grace_seconds: float = 10.0

    def __init__(
        self,
        executable: str | Path,
        *,
        timeout: float = 60.0,
        runner_path: str | Path | None = None,
    ) -> None:
        self.executable = Path(executable)
        self.timeout = float(timeout)
        self.runner_path = Path(runner_path) if runner_path is not None else default_runner_path()

        if not self.executable.is_file():
            raise FreeCadNotFoundError(f"FreeCAD executable not found: {self.executable}")
        if not self.runner_path.is_file():
            raise FreeCadNotFoundError(f"FreeCAD bridge runner missing: {self.runner_path}")

    @classmethod
    def from_settings(cls, settings: Any, *, environ: Mapping[str, str] | None = None) -> FreeCadBridge:
        """Build a bridge from project settings, discovering FreeCAD if needed.

        Raises:
            FreeCadNotFoundError: If no FreeCAD console executable is available.
        """
        executable = find_freecad_executable(getattr(settings, "freecad_executable", None), environ=environ)
        if executable is None:
            raise FreeCadNotFoundError(
                "No FreeCAD console executable found. Install FreeCAD or set "
                "FREECAD_MCP_FREECAD_EXECUTABLE to the freecadcmd/FreeCADCmd path."
            )
        return cls(executable, timeout=getattr(settings, "freecad_timeout_seconds", 60.0))

    @classmethod
    def _register_operation(cls, request_id: str | None, operation_info: dict[str, Any]) -> None:
        """Register a running operation for cancellation tracking."""
        if request_id:
            with cls._registry_lock:
                cls._running_operations[request_id] = operation_info

    @classmethod
    def _update_operation_pid(cls, request_id: str | None, pid: int) -> None:
        if request_id:
            with cls._registry_lock:
                info = cls._running_operations.get(request_id)
                if info is not None:
                    info["pid"] = pid

    @classmethod
    def _update_operation_job(cls, request_id: str | None, job: Any) -> None:
        if request_id:
            with cls._registry_lock:
                info = cls._running_operations.get(request_id)
                if info is not None:
                    info["job"] = job

    @classmethod
    def _unregister_operation(cls, request_id: str | None) -> dict[str, Any] | None:
        """Unregister and return a running operation."""
        if request_id:
            with cls._registry_lock:
                return cls._running_operations.pop(request_id, None)
        return None

    @staticmethod
    def _cooperative_cancel_signal(op: Any, params: Any, request_id: Any = None) -> Path | None:
        """Return the cancel-signal path for a cooperative solver cancel.

        Only solver ops carrying a usable ``workspace`` + ``document_id``
        qualify, and only when the analysis directory already exists (the
        runner is executing inside it). The filename is scoped to
        ``request_id`` so a signal written for one operation can never be
        mistaken for (or deleted as stale by) another. Anything else
        returns ``None`` so cancellation falls back to hard process-tree
        termination.
        """
        if op not in _COOPERATIVE_CANCEL_OPS:
            return None
        if not isinstance(params, dict):
            return None
        workspace = params.get("workspace")
        document_id = params.get("document_id")
        if not isinstance(workspace, (str, os.PathLike)) or not str(workspace):
            return None
        if not isinstance(document_id, str) or not document_id:
            return None
        if "/" in document_id or "\\" in document_id or "\x00" in document_id:
            return None
        if document_id in (".", ".."):
            return None
        signal_dir = Path(workspace) / "fem" / document_id
        if not signal_dir.is_dir():
            return None
        return signal_dir / solver_cancel_signal_name(request_id)

    @classmethod
    def cancel_operation(cls, request_id: str) -> dict[str, Any]:
        """Cancel a running operation by request_id.

        This terminates the FreeCAD child process and its entire process tree.

        Args:
            request_id: The request ID of the operation to cancel.

        Returns:
            Dict with cancellation status and details.
        """
        with cls._registry_lock:
            operation_info = cls._running_operations.get(request_id)

        if operation_info is None:
            return {
                "ok": False,
                "error": f"No running operation found with request_id: {request_id}",
                "error_code": "not_found",
            }

        # Cooperative cancellation for solver ops: ask the runner to stop
        # only the solver subprocess (bounded capture polls the signal),
        # publish its bounded logs, and record the failed attempt, then
        # exit normally so the operation unregisters. Hard-terminating the
        # FreeCAD child here would kill the runner mid-finalization and
        # lose that evidence. If the runner does not finalize within the
        # grace window, fall through to hard termination below (MB-3).
        signal_path = cls._cooperative_cancel_signal(
            operation_info.get("op"), operation_info.get("params"), request_id
        )
        if signal_path is not None:
            try:
                signal_path.write_text("cancel\n", encoding="utf-8")
            except OSError:
                signal_path = None
        if signal_path is not None:
            deadline = time.monotonic() + float(cls._cooperative_cancel_grace_seconds)
            while time.monotonic() < deadline:
                with cls._registry_lock:
                    if request_id not in cls._running_operations:
                        break
                time.sleep(0.05)
            with cls._registry_lock:
                finalized = request_id not in cls._running_operations
            if finalized:
                # Registry removal alone does not prove the runner consumed
                # the cancel: the operation may have completed successfully
                # in the race window (registry removal follows any outcome).
                # The runner rewrites the signal content to "cancelled" when
                # it aborts the operation because of the signal, and cleanup
                # deliberately preserves that marker for this check. Report
                # cancelled=True only when the marker is present.
                consumed = False
                try:
                    if signal_path.is_file() and signal_path.read_text(
                        encoding="utf-8", errors="replace"
                    ).strip() == "cancelled":
                        consumed = True
                except OSError:
                    consumed = False
                try:
                    signal_path.unlink(missing_ok=True)
                except OSError:
                    pass
                return {
                    "ok": True,
                    "cancelled": consumed,
                    "cooperative": True,
                    "request_id": request_id,
                    "pid": operation_info.get("pid"),
                }
            # Grace expired: re-read the registry entry (pid/job callbacks
            # may have updated it) and hard-terminate below.
            with cls._registry_lock:
                refreshed = cls._running_operations.get(request_id)
            if refreshed is not None:
                operation_info = refreshed

        # Grace expired (or no cooperative path): remove the signal so a
        # lingering runner cannot consume it after hard termination begins.
        if signal_path is not None:
            try:
                signal_path.unlink(missing_ok=True)
            except OSError:
                pass

        # Terminate the process tree. Prefer the Job Object that actually
        # owns the running child (stored via job_callback in
        # run_with_job_object): descendants inherit that job at creation, so
        # terminating it kills the whole tree. The PID fallback fabricates a
        # second job for a process that may already belong to the first job,
        # which cannot reach descendants created under the original job.
        pid = operation_info.get("pid")
        cancelled = False
        termination_error = None
        job = operation_info.get("job")
        if job is not None:
            try:
                cancelled = bool(job.terminate(exit_code=1))
            except Exception as exc:
                termination_error = exc
        elif pid is not None:
            try:
                from .process_tree import terminate_process_tree

                cancelled = terminate_process_tree(pid, exit_code=1)
            except Exception as exc:
                termination_error = exc

        # Remove from registry (always, even on termination failure)
        with cls._registry_lock:
            cls._running_operations.pop(request_id, None)

        if termination_error is not None:
            return {
                "ok": False,
                "error": f"Failed to terminate process tree: {termination_error}",
                "error_code": "termination_failed",
            }

        return {
            "ok": True,
            "cancelled": cancelled,
            "request_id": request_id,
            "pid": pid,
        }

    def run(
        self,
        op: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = None,
        request_id: str | None = None,
    ) -> dict[str, Any]:
        """Execute ``op`` in FreeCAD and return its result payload.

        Raises:
            FreeCadTimeoutError: If FreeCAD does not finish in time.
            FreeCadExecutionError: If FreeCAD exits without producing a response.
            FreeCadResponseError: If the response envelope is malformed.
            FreeCadOperationError: If FreeCAD reports a structured failure.
        """
        request = {"op": op, "params": dict(params or {})}
        if request_id is not None:
            request["request_id"] = request_id
        effective_timeout = self.timeout if timeout is None else float(timeout)
        windows_target = os.name != "nt" and (
            is_windows_path(self.executable) or self.executable.suffix.lower() == ".exe"
        )
        target = "windows" if windows_target else "native"

        # When targeting Windows FreeCAD (e.g. WSL launching freecadcmd.exe),
        # translate any workspace path so the Windows child can open it.
        # ``to_windows`` leaves already-Windows paths untouched (no double
        # conversion) and native targets are never translated.
        if target == "windows":
            request_params = request.setdefault("params", {})
            if request_params.get("workspace"):
                request_params["workspace"] = to_windows(request_params["workspace"])

        with tempfile.TemporaryDirectory(prefix="freecad-mcp-") as workdir:
            work = Path(workdir)
            request_path = work / "request.json"
            response_path = work / "response.json"
            request_path.write_text(json.dumps(request), encoding="utf-8")

            env = dict(os.environ)
            env["FREECAD_MCP_REQUEST"] = str(request_path)
            env["FREECAD_MCP_RESPONSE"] = str(response_path)
            if request_id is not None:
                env["FREECAD_MCP_REQUEST_ID"] = request_id

            # Ensure the Windows FreeCAD child never receives an unusable WSL
            # workspace path: translate an explicit env var, or fall back to a
            # translated default workspace derived from the current directory.
            if target == "windows":
                if env.get(WORKSPACE_ENV):
                    env[WORKSPACE_ENV] = to_windows(env[WORKSPACE_ENV])
                else:
                    env[WORKSPACE_ENV] = str(to_windows(Path.cwd() / DEFAULT_WORKSPACE))

            runner_path = for_target(self.runner_path.resolve(), target)
            runner_code = f"import runpy; runpy.run_path({runner_path!r}, run_name='__main__')"

            cmd = [
                str(self.executable),
                "-c",
                runner_code,
                "--pass",
                for_target(request_path, target),
                for_target(response_path, target),
            ]

            # Track the operation for cancellation support. ``params`` is
            # retained so cooperative solver cancellation can locate the
            # analysis directory; it is never echoed in responses.
            operation_info = {
                "request_id": request_id,
                "op": op,
                "params": dict(request.get("params") or {}),
                "started_at": time.time(),
                "cmd": cmd,
                "workdir": workdir,
            }
            self._register_operation(request_id, operation_info)

            try:
                # Use Job Object on Windows for reliable process tree management
                if win32_available() and sys.platform == "win32":
                    completed = run_with_job_object(
                    cmd,
                    cwd=None,
                    timeout=effective_timeout,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env=env,
                    pid_callback=lambda pid: self._update_operation_pid(request_id, pid),
                    job_callback=lambda job: self._update_operation_job(request_id, job),
                )
                else:
                    completed = subprocess.run(  # noqa: S603 - explicit argv, no shell
                        cmd,
                        env=env,
                        capture_output=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=effective_timeout,
                        check=False,
                    )
            except subprocess.TimeoutExpired as exc:
                # Unregister the operation
                self._unregister_operation(request_id)
                raise FreeCadTimeoutError(
                    f"FreeCAD did not finish operation {op!r} within {effective_timeout:.0f}s.",
                    timeout=effective_timeout,
                ) from exc
            except subprocess.SubprocessError as exc:
                # Managed-launch containment failure (e.g. Windows Job Object
                # assignment refused): child was not resumed. Surface it in
                # the Bridge error family instead of leaking a raw
                # subprocess exception to MCP-layer callers.
                self._unregister_operation(request_id)
                raise FreeCadExecutionError(
                    f"FreeCAD launch failed for operation {op!r}: {exc}",
                    returncode=None,
                    stdout="",
                    stderr="",
                ) from exc
            except Exception as exc:
                self._unregister_operation(request_id)
                raise

            # Unregister on completion
            self._unregister_operation(request_id)

            stdout_tail = _tail(completed.stdout)
            stderr_tail = _tail(completed.stderr)

            if not response_path.is_file():
                raise FreeCadExecutionError(
                    f"FreeCAD produced no response for operation {op!r} (exit code {completed.returncode}).",
                    returncode=completed.returncode,
                    stdout=stdout_tail,
                    stderr=stderr_tail,
                )

            try:
                envelope = json.loads(response_path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise FreeCadResponseError(
                    f"Could not parse FreeCAD response for {op!r}: {exc}",
                    request_id=request_id,
                    stdout=stdout_tail,
                    stderr=stderr_tail,
                ) from exc

        if not isinstance(envelope, dict) or not isinstance(envelope.get("ok"), bool):
            raise FreeCadResponseError(
                f"Unexpected FreeCAD response envelope for {op!r}: {envelope!r}",
                request_id=request_id,
                stdout=stdout_tail,
                stderr=stderr_tail,
            )

        if not envelope["ok"]:
            error = envelope.get("error")
            if isinstance(error, dict):
                message = str(error.get("message", "FreeCAD reported a failure."))
                error_type = str(error.get("type", "Error"))
                env_request_id = error.get("request_id") or request_id
                stage = error.get("stage")
                details = _bound_details(error.get("details"), stdout_tail=stdout_tail, stderr_tail=stderr_tail)
            else:
                message = str(error or "FreeCAD reported a failure.")
                error_type = "Error"
                env_request_id = request_id
                stage = None
                details = _bound_details(None, stdout_tail=stdout_tail, stderr_tail=stderr_tail)
            # A top-level envelope error_code is authoritative when the nested
            # error object omits it (alternate envelope producers).
            error_code = resolve_error_code(error, envelope)
            raise FreeCadOperationError(
                message,
                error_type=error_type,
                error_code=error_code,
                request_id=env_request_id,
                stage=stage,
                details=details,
            )

        if "result" not in envelope:
            raise FreeCadResponseError(
                f"Successful FreeCAD response for {op!r} has no 'result': {envelope!r}",
                request_id=request_id,
                stdout=stdout_tail,
                stderr=stderr_tail,
            )
        result = envelope.get("result")
        return result if isinstance(result, dict) else {"value": result}

    def ping(self, message: str = "pong") -> dict[str, Any]:
        """Round-trip a trivial operation to prove the bridge works."""
        return self.run(OP_PING, {"message": message})

    def get_version(self) -> dict[str, Any]:
        """Return FreeCAD version and interpreter details."""
        return self.run(OP_GET_VERSION)


def _tail(text: str | None) -> str:
    if not text:
        return ""
    return text[-_STREAM_TAIL:]


def _bound_details(
    details: Any,
    *,
    stdout_tail: str = "",
    stderr_tail: str = "",
) -> dict[str, Any] | None:
    """Bound diagnostic details: max 8 keys, string values max 200 chars.

    Includes stdout/stderr tails when provided, then fills remaining slots
    from the supplied details mapping.  Never includes raw request parameters.
    """
    bounded: dict[str, Any] = {}
    if stdout_tail:
        bounded["stdout_tail"] = stdout_tail
    if stderr_tail:
        bounded["stderr_tail"] = stderr_tail
    if isinstance(details, dict):
        for key, value in details.items():
            if len(bounded) >= _DETAIL_MAX_KEYS:
                break
            key_str = str(key)
            if key_str in bounded:
                continue
            if isinstance(value, str):
                value = value[:_DETAIL_MAX_VALUE_LEN]
            bounded[key_str] = value
    return bounded or None
