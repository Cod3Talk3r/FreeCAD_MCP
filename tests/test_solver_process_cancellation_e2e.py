"""MB-3 controlled live Windows Bridge cancellation E2E test.

Disposable integration test (Windows + real FreeCAD only) that validates
process-tree cancellation through the *production* ``FreeCadBridge``:

* ``FreeCadBridge.run()`` launches the real ``freecadcmd.exe`` child under
  the production Windows Job Object (``process_tree.run_with_job_object``).
* A test-only runner script (written to a unique ``tmp_path`` and supplied
  via the existing ``FreeCadBridge(runner_path=...)`` parameter) spawns a
  harmless ``python -c "time.sleep(...)"`` descendant from inside the
  FreeCAD process, records both PIDs to an evidence file, and stays alive
  until cancelled. No production operation/tool is added and no user
  document/workspace is touched.
* The descendant inherits the production Job Object at creation (no
  breakaway flag), so terminating that job must kill both processes.

Findings that motivated the accompanying production fixes: ``create_job``
passed ``None`` as the pywin32 job name (always ``TypeError``, swallowed),
so no job was ever created; ``cancel_operation`` fabricated a *second* job
for a PID with a handle missing ``PROCESS_SET_QUOTA``; the timeout path
raised before closing job/process/pipe handles; and a failed job
assignment silently resumed the child unmanaged (now fail-closed).

Safety: process identity is established with retained, *observation-only*
handles (no PROCESS_TERMINATE) whose targets are verified by image name
AND by membership in the operation's captured Job Object at acquisition
time. Termination is performed only through the production cancellation
lifecycle / owning Job Object, never by reopening or trusting a bare PID.
If ownership cannot be established the test fails explicitly.

Skipped unless: Windows, pywin32 available, and a FreeCAD console
executable is discoverable. Module import is safe on non-Windows.
"""

from __future__ import annotations

import ctypes
import json
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes
from pathlib import Path

import pytest

from freecad_mcp.freecad_bridge import FreeCadBridge, find_freecad_executable
from freecad_mcp.freecad_bridge.process_tree import win32_available

_DISCOVERED = find_freecad_executable()

requires_live_bridge = pytest.mark.skipif(
    sys.platform != "win32" or _DISCOVERED is None or not win32_available(),
    reason="MB-3 live cancellation E2E requires Windows + pywin32 + a FreeCAD console executable.",
)

requires_win32 = pytest.mark.skipif(
    sys.platform != "win32" or not win32_available(),
    reason="requires Windows + pywin32",
)

# Test-only child runner. Written to tmp_path per test; dispatched by the
# production Bridge exactly like the real runner (via --pass argv paths).
_MB3_RUNNER_SOURCE = '''
import json
import os
import subprocess
import sys
import time
from pathlib import Path

argv = sys.argv[1:]
paths = argv[argv.index("--pass") + 1:]
req_path, resp_path = paths[:2]
req = json.loads(Path(req_path).read_text(encoding="utf-8"))
params = req.get("params") or {}

if req.get("op") == "mb3_test_sleep":
    evidence_path = Path(params["evidence_path"])
    sleep_s = float(params.get("sleep_seconds", 90))
    parent_s = float(params.get("parent_sleep_seconds", sleep_s + 30))
    requested_exe = params.get("descendant_exe") or ""
    sibling_py = Path(sys.executable).with_name("python.exe")
    if requested_exe and Path(requested_exe).is_file():
        exe = requested_exe
    elif sibling_py.is_file():
        exe = str(sibling_py)
    else:
        exe = sys.executable
    child = subprocess.Popen(
        [exe, "-c", "import time; time.sleep(%r)" % sleep_s],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    evidence = {
        "freecad_pid": os.getpid(),
        "descendant_pid": child.pid,
        "descendant_exe": exe,
        "started_at": time.time(),
    }
    evidence_path.write_text(json.dumps(evidence), encoding="utf-8")
    time.sleep(parent_s)
    try:
        child.wait(timeout=5)
    except Exception:
        try:
            child.kill()
        except Exception:
            pass
    Path(resp_path).write_text(
        json.dumps({"ok": True, "op": req["op"], "result": evidence}), encoding="utf-8"
    )
else:
    Path(resp_path).write_text(
        json.dumps(
            {
                "ok": False,
                "op": req.get("op"),
                "error": {
                    "type": "UnknownOperationError",
                    "message": "mb3 test runner only handles mb3_test_sleep",
                },
            }
        ),
        encoding="utf-8",
    )
'''

# --- Verified process-handle helpers (Windows only; guarded at import) ---
_KERNEL32 = (
    ctypes.WinDLL("kernel32", use_last_error=True) if sys.platform == "win32" else None
)
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_SYNCHRONIZE = 0x00100000
_STILL_ACTIVE = 259
_WAIT_OBJECT_0 = 0
_WAIT_TIMEOUT = 258

if _KERNEL32 is not None:
    _KERNEL32.OpenProcess.argtypes = [ctypes.c_ulong, wintypes.BOOL, ctypes.c_ulong]
    _KERNEL32.OpenProcess.restype = ctypes.c_void_p
    _KERNEL32.CloseHandle.argtypes = [ctypes.c_void_p]
    _KERNEL32.CloseHandle.restype = wintypes.BOOL
    _KERNEL32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    _KERNEL32.GetExitCodeProcess.restype = wintypes.BOOL
    _KERNEL32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    _KERNEL32.WaitForSingleObject.restype = ctypes.c_ulong
    # Test-only TerminateProcess (fail-closed unit test callback cleanup).
    _KERNEL32.TerminateProcess.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    _KERNEL32.TerminateProcess.restype = wintypes.BOOL
    _KERNEL32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_wchar_p,
        ctypes.POINTER(ctypes.c_ulong),
    ]
    _KERNEL32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    # Win32 BOOL is a 32-bit int (wintypes.BOOL), NOT ctypes.c_bool (1 byte):
    # IsProcessInJob writes a 4-byte result through this pointer.
    _KERNEL32.IsProcessInJob.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.BOOL),
    ]
    _KERNEL32.IsProcessInJob.restype = wintypes.BOOL


def _open_verified_handle(pid: int, expected_exe_name: str, job: object) -> int:
    """Open ``pid`` observation-only (SYNCHRONIZE|QUERY, no TERMINATE) and
    verify BOTH image name and membership in the operation's owning Job
    Object. The retained handle pins the original process object for
    observation; it deliberately carries no termination rights, so the
    test cannot terminate through it at all — destructive cleanup goes
    exclusively through the production job/cancel path. Raises
    AssertionError on any verification/observation failure."""
    assert _KERNEL32 is not None
    job_handle = getattr(job, "_job_handle", None)
    if job_handle is None:
        raise AssertionError("owning job handle unavailable; refusing process ownership")
    handle = _KERNEL32.OpenProcess(
        _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION,
        False,
        pid,
    )
    if not handle:
        raise AssertionError(f"OpenProcess failed for pid={pid}: GetLastError={ctypes.get_last_error()}")
    try:
        buffer = ctypes.create_unicode_buffer(32768)
        size = ctypes.c_ulong(32768)
        if not _KERNEL32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            raise AssertionError(
                f"QueryFullProcessImageNameW failed for pid={pid}: GetLastError={ctypes.get_last_error()}"
            )
        actual_name = Path(buffer.value).name.lower()
        if actual_name != expected_exe_name.lower():
            raise AssertionError(
                f"pid={pid} image {actual_name!r} != expected {expected_exe_name!r}; refusing ownership"
            )
        in_job = wintypes.BOOL(False)
        if not _KERNEL32.IsProcessInJob(handle, int(job_handle), ctypes.byref(in_job)):
            raise AssertionError(
                f"IsProcessInJob failed for pid={pid}: GetLastError={ctypes.get_last_error()}"
            )
        if not in_job.value:
            raise AssertionError(
                f"pid={pid} is NOT a member of the operation Job Object; refusing ownership"
            )
    except BaseException:
        _KERNEL32.CloseHandle(handle)
        raise
    return int(handle)


def _handle_exit_code(handle: int) -> int:
    assert _KERNEL32 is not None
    exit_code = ctypes.c_ulong(0)
    if not _KERNEL32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
        raise AssertionError(
            f"GetExitCodeProcess failed: GetLastError={ctypes.get_last_error()}"
        )
    return int(exit_code.value)


def _handle_alive(handle: int) -> bool:
    return _handle_exit_code(handle) == _STILL_ACTIVE


def _wait_handle_dead(handle: int, timeout: float = 15.0) -> bool:
    """Wait on the retained handle; query failures raise, never fake 'dead'."""
    assert _KERNEL32 is not None
    result = _KERNEL32.WaitForSingleObject(handle, int(timeout * 1000))
    if result == _WAIT_OBJECT_0:
        return True
    if result == _WAIT_TIMEOUT:
        return False
    raise AssertionError(
        f"WaitForSingleObject failed (result={result}): GetLastError={ctypes.get_last_error()}"
    )


def _close_handles(handles: dict[str, int]) -> None:
    if _KERNEL32 is None:
        return
    for handle in handles.values():
        try:
            _KERNEL32.CloseHandle(handle)
        except Exception:
            pass
    handles.clear()


def _descendant_exe() -> str:
    """Standalone Python for the descendant: FreeCAD sibling, else ours."""
    assert _DISCOVERED is not None
    sibling = Path(str(_DISCOVERED)).with_name("python.exe")
    return str(sibling) if sibling.is_file() else sys.executable


def _registry_entry(request_id: str) -> dict | None:
    with FreeCadBridge._registry_lock:
        entry = FreeCadBridge._running_operations.get(request_id)
        return dict(entry) if entry is not None else None


def _make_bridge(tmp_path: Path) -> FreeCadBridge:
    assert _DISCOVERED is not None  # guarded by requires_live_bridge skip
    runner_path = tmp_path / "mb3_test_runner.py"
    runner_path.write_text(_MB3_RUNNER_SOURCE, encoding="utf-8")
    return FreeCadBridge(_DISCOVERED, timeout=120, runner_path=runner_path)


def _wait_for_evidence(
    evidence_path: Path, request_id: str, job_holder: dict, timeout: float = 60.0
) -> dict:
    """Poll evidence file; capture the owning Job object from the registry
    as soon as polling observes it. Production publishes the job before
    resuming the child, but polling may observe it only after resumption;
    the job object remains registered until teardown either way, which is
    what ownership verification and teardown rely on."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        entry = _registry_entry(request_id)
        if entry is not None and entry.get("job") is not None:
            job_holder["job"] = entry["job"]
        if evidence_path.is_file():
            try:
                return json.loads(evidence_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        time.sleep(0.1)
    raise AssertionError(f"evidence file never appeared: {evidence_path}")


def _capture_handles(evidence: dict, job: object, handles: dict[str, int]) -> dict[str, int]:
    """Populate ``handles`` incrementally (partial acquisition stays
    caller-owned and closable) with membership-verified observation handles."""
    handles["freecad"] = _open_verified_handle(
        int(evidence["freecad_pid"]), Path(str(_DISCOVERED)).name, job
    )
    handles["descendant"] = _open_verified_handle(
        int(evidence["descendant_pid"]), Path(str(evidence["descendant_exe"])).name, job
    )
    return handles


def _teardown(
    request_id: str,
    thread: threading.Thread | None,
    job_holder: dict,
    handles: dict[str, int],
) -> list[str]:
    """Ownership-safe teardown for every outcome (including failures
    before evidence exists): production cancel, then the captured owning
    Job Object (terminate, with close as kill-on-close fallback). Retained
    handles are observation-only and are never used to terminate. Returns
    a list of teardown problems (empty on clean teardown); secondary
    failures are reported, never silently swallowed."""
    problems: list[str] = []
    try:
        if _registry_entry(request_id) is not None:
            result = FreeCadBridge.cancel_operation(request_id)
            if not result.get("ok") and result.get("error_code") != "not_found":
                problems.append(f"cancel_operation during teardown: {result!r}")
    except Exception as exc:  # noqa: BLE001 - reported in problems
        problems.append(f"cancel_operation raised {type(exc).__name__}: {exc}")
    job = job_holder.get("job")
    if job is not None and getattr(job, "_active", False):
        try:
            if not job.terminate(exit_code=1):
                problems.append("job.terminate returned False during teardown")
                try:
                    job.close()
                except Exception as exc:  # noqa: BLE001
                    problems.append(f"job.close fallback raised {type(exc).__name__}: {exc}")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"job.terminate raised {type(exc).__name__}: {exc}")
    if thread is not None:
        thread.join(timeout=10)
        if thread.is_alive():
            problems.append("bridge thread still alive after teardown join")
            if job is not None:
                try:
                    job.close()
                except Exception as exc:  # noqa: BLE001
                    problems.append(f"job.close after stuck thread raised {type(exc).__name__}: {exc}")
    for handle in list(handles.values()):
        try:
            if not _wait_handle_dead(handle, timeout=5.0):
                problems.append("observed process still alive after teardown job termination")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"handle wait during teardown failed: {exc}")
    return problems


def _report_teardown_problems(problems: list[str]) -> None:
    if problems:
        message = "; ".join(problems)
        print(f"MB3-TEARDOWN-PROBLEMS {message}")
        raise AssertionError(f"teardown problems: {message}")


def _run_in_thread(bridge: FreeCadBridge, request_id: str, params: dict, box: dict, **run_kw) -> threading.Thread:
    def run_it() -> None:
        try:
            box["result"] = bridge.run("mb3_test_sleep", params, request_id=request_id, **run_kw)
        except Exception as exc:  # noqa: BLE001 - recorded for assertions
            box["error"] = f"{type(exc).__name__}: {exc}"
        box["finished_at"] = time.time()

    thread = threading.Thread(target=run_it, daemon=True)
    thread.start()
    return thread


@requires_live_bridge
def test_mb3_live_bridge_cancellation_kills_process_tree(tmp_path: Path) -> None:
    """cancel_operation terminates real freecadcmd + its descendant."""
    bridge = _make_bridge(tmp_path)
    evidence_path = tmp_path / "evidence.json"
    request_id = f"mb3-e2e-{uuid.uuid4().hex[:12]}"
    box: dict = {}
    job_holder: dict = {}
    handles: dict[str, int] = {}
    thread = _run_in_thread(
        bridge,
        request_id,
        {"evidence_path": str(evidence_path), "sleep_seconds": 90, "descendant_exe": _descendant_exe()},
        box,
    )
    try:
        evidence = _wait_for_evidence(evidence_path, request_id, job_holder)
        _capture_handles(evidence, job_holder.get("job"), handles)
        freecad_pid = int(evidence["freecad_pid"])
        descendant_pid = int(evidence["descendant_pid"])

        # Registry tracks the real child PID and the owning Job Object.
        entry = _registry_entry(request_id)
        assert entry is not None, "operation must be registered while running"
        assert entry.get("pid") == freecad_pid
        assert entry.get("job") is not None, "owning Job Object must be stored while running"
        assert job_holder.get("job") is entry.get("job")

        # Both processes alive before cancellation (via retained handles).
        assert _handle_alive(handles["freecad"]), f"freecad pid {freecad_pid} not alive"
        assert _handle_alive(handles["descendant"]), f"descendant pid {descendant_pid} not alive"
        print(
            f"MB3-EVIDENCE freecad_pid={freecad_pid} descendant_pid={descendant_pid} "
            f"descendant_exe={evidence['descendant_exe']} both_alive_before_cancel=True"
        )

        # Actual production cancellation path.
        result = FreeCadBridge.cancel_operation(request_id)
        assert result.get("ok") is True, result
        assert result.get("cancelled") is True, result
        assert result.get("pid") == freecad_pid, result

        # Repeated cancellation is safe (already removed -> not_found).
        repeat = FreeCadBridge.cancel_operation(request_id)
        assert repeat.get("ok") is False, repeat
        assert repeat.get("error_code") == "not_found", repeat

        # Bridge run() unwinds promptly with no response (child killed).
        thread.join(timeout=20)
        assert not thread.is_alive(), "bridge thread did not unwind after cancel"
        assert str(box.get("error", "")).startswith("FreeCadExecutionError"), box

        # Registry entry removed; job released; both processes terminated.
        assert _registry_entry(request_id) is None
        job = job_holder["job"]
        assert getattr(job, "_job_handle", None) is None, "job handle not released after unwind"
        assert getattr(job, "_active", True) is False, "job manager still active after unwind"
        assert _wait_handle_dead(handles["freecad"]), f"freecad pid {freecad_pid} survived cancel"
        assert _wait_handle_dead(handles["descendant"]), f"descendant pid {descendant_pid} survived cancel"
        print(
            f"MB3-EVIDENCE freecad_pid={freecad_pid} descendant_pid={descendant_pid} "
            "both_dead_after_cancel=True registry_clean=True job_released=True"
        )
    finally:
        _problems = _teardown(request_id, thread, job_holder, handles)
        _close_handles(handles)
        _report_teardown_problems(_problems)


@requires_live_bridge
def test_mb3_live_bridge_timeout_kills_process_tree(tmp_path: Path) -> None:
    """Bridge timeout terminates the complete real process tree."""
    bridge = _make_bridge(tmp_path)
    evidence_path = tmp_path / "evidence.json"
    request_id = f"mb3-timeout-{uuid.uuid4().hex[:12]}"
    box: dict = {}
    job_holder: dict = {}
    handles: dict[str, int] = {}
    thread = _run_in_thread(
        bridge,
        request_id,
        {"evidence_path": str(evidence_path), "sleep_seconds": 90, "descendant_exe": _descendant_exe()},
        box,
        timeout=3.0,
    )
    try:
        evidence = _wait_for_evidence(evidence_path, request_id, job_holder)
        _capture_handles(evidence, job_holder.get("job"), handles)
        freecad_pid = int(evidence["freecad_pid"])
        descendant_pid = int(evidence["descendant_pid"])

        thread.join(timeout=30)
        assert not thread.is_alive(), "bridge thread did not unwind after timeout"
        assert str(box.get("error", "")).startswith("FreeCadTimeoutError"), box
        assert _wait_handle_dead(handles["freecad"]), f"freecad pid {freecad_pid} survived timeout"
        assert _wait_handle_dead(handles["descendant"]), f"descendant pid {descendant_pid} survived timeout"
        assert _registry_entry(request_id) is None
        job = job_holder.get("job")
        assert job is not None and getattr(job, "_job_handle", None) is None, "timeout job not released"
        print(
            f"MB3-EVIDENCE-TIMEOUT freecad_pid={freecad_pid} "
            f"descendant_pid={descendant_pid} both_dead_after_timeout=True job_released=True"
        )
    finally:
        _problems = _teardown(request_id, thread, job_holder, handles)
        _close_handles(handles)
        _report_teardown_problems(_problems)


@requires_live_bridge
def test_mb3_cancel_after_completion_leaves_unrelated_processes_alone(
    tmp_path: Path,
) -> None:
    """Natural completion + late (post-completion) cancel: not_found, and an
    unrelated test-owned process outside any Bridge job is unaffected."""
    bridge = _make_bridge(tmp_path)
    evidence_path = tmp_path / "evidence.json"
    request_id = f"mb3-complete-{uuid.uuid4().hex[:12]}"
    box: dict = {}
    job_holder: dict = {}
    handles: dict[str, int] = {}
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    thread = _run_in_thread(
        bridge,
        request_id,
        {
            "evidence_path": str(evidence_path),
            "sleep_seconds": 1,
            "parent_sleep_seconds": 2,
            "descendant_exe": _descendant_exe(),
        },
        box,
        timeout=60,
    )
    try:
        evidence = _wait_for_evidence(evidence_path, request_id, job_holder)
        _capture_handles(evidence, job_holder.get("job"), handles)
        thread.join(timeout=30)
        assert not thread.is_alive()
        result = box.get("result") or {}
        assert int(result["freecad_pid"]) == int(evidence["freecad_pid"])
        assert int(result["descendant_pid"]) == int(evidence["descendant_pid"])
        assert _registry_entry(request_id) is None
        assert _wait_handle_dead(handles["freecad"])
        assert _wait_handle_dead(handles["descendant"])
        assert unrelated.poll() is None

        late = FreeCadBridge.cancel_operation(request_id)
        assert late.get("ok") is False
        assert late.get("error_code") == "not_found"
        assert unrelated.poll() is None
        print(
            "MB3-EVIDENCE-COMPLETION post_completion_cancel=not_found unrelated_alive=True"
        )
    finally:
        _problems = _teardown(request_id, thread, job_holder, handles)
        _close_handles(handles)
        if unrelated.poll() is None:
            unrelated.terminate()
            try:
                unrelated.wait(timeout=10)
            except subprocess.TimeoutExpired:
                unrelated.kill()
        _report_teardown_problems(_problems)


@requires_live_bridge
def test_mb3_cancel_near_completion_leaves_unrelated_processes_alone(
    tmp_path: Path,
) -> None:
    """True near-completion race (bounded): cancellation is issued while the
    child is finishing. Either outcome (cancelled, or completed first) is
    legitimate; in both cases the tree must be gone, the registry clean,
    and the unrelated process untouched."""
    bridge = _make_bridge(tmp_path)
    evidence_path = tmp_path / "evidence.json"
    request_id = f"mb3-race-{uuid.uuid4().hex[:12]}"
    box: dict = {}
    job_holder: dict = {}
    handles: dict[str, int] = {}
    unrelated = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    thread = _run_in_thread(
        bridge,
        request_id,
        {
            "evidence_path": str(evidence_path),
            "sleep_seconds": 3,
            "parent_sleep_seconds": 3,
            "descendant_exe": _descendant_exe(),
        },
        box,
        timeout=60,
    )
    try:
        evidence = _wait_for_evidence(evidence_path, request_id, job_holder)
        _capture_handles(evidence, job_holder.get("job"), handles)
        # Evidence appears shortly after child start; parent runs ~3s total.
        time.sleep(2.4)
        cancel_result = FreeCadBridge.cancel_operation(request_id)
        thread.join(timeout=20)
        assert not thread.is_alive(), "bridge thread did not unwind in race test"
        # Only two legitimate outcomes; anything else fails the test.
        if cancel_result.get("cancelled") is True:
            assert cancel_result.get("ok") is True, cancel_result
            assert str(box.get("error", "")).startswith("FreeCadExecutionError"), box
            outcome = "cancelled"
        elif cancel_result.get("error_code") == "not_found":
            assert "result" in box, box
            outcome = "completed_first"
        else:
            raise AssertionError(f"unexpected race cancellation outcome: {cancel_result!r} box={box!r}")
        assert _wait_handle_dead(handles["freecad"])
        assert _wait_handle_dead(handles["descendant"])
        assert _registry_entry(request_id) is None
        assert unrelated.poll() is None
        print(
            f"MB3-EVIDENCE-RACE freecad_pid={evidence['freecad_pid']} "
            f"descendant_pid={evidence['descendant_pid']} outcome={outcome} "
            "both_dead=True registry_clean=True unrelated_alive=True"
        )
    finally:
        _problems = _teardown(request_id, thread, job_holder, handles)
        _close_handles(handles)
        if unrelated.poll() is None:
            unrelated.terminate()
            try:
                unrelated.wait(timeout=10)
            except subprocess.TimeoutExpired:
                unrelated.kill()
        _report_teardown_problems(_problems)


@requires_win32
def test_mb3_run_with_job_object_fails_closed_without_containment(monkeypatch) -> None:
    """If Job creation/assignment fails, the suspended child is terminated
    (confirmed signalled through an independently retained callback handle),
    never resumed, and an error surfaces. A forced TerminateProcess failure
    is surfaced distinctly instead of being swallowed."""
    import win32process

    from freecad_mcp.freecad_bridge.process_tree import (
        ProcessTreeManager,
        run_with_job_object,
    )

    cmd = [sys.executable, "-c", "import time; time.sleep(30)"]
    assert _KERNEL32 is not None

    # Spy: the suspended child must never be resumed on containment failure.
    resume_calls: list[int] = []
    real_resume = win32process.ResumeThread

    def resume_spy(handle):  # type: ignore[no-untyped-def]
        resume_calls.append(1)
        return real_resume(handle)

    monkeypatch.setattr(win32process, "ResumeThread", resume_spy)

    def run_expect_failclosed() -> tuple[int, int]:
        """Run expecting fail-closed; retain a terminate-capable handle from
        pid_callback (identity is certain at that synchronous instant: the
        just-created suspended child)."""
        captured: dict[str, int] = {}

        def pid_callback(pid: int) -> None:
            handle = _KERNEL32.OpenProcess(
                _PROCESS_TERMINATE | _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION,
                False,
                pid,
            )
            assert handle, f"callback OpenProcess failed pid={pid}"
            captured["pid"] = pid
            captured["handle"] = int(handle)

        with pytest.raises(subprocess.SubprocessError, match="Job Object"):
            run_with_job_object(
                cmd, timeout=10, capture_output=True, text=True, pid_callback=pid_callback
            )
        return captured["pid"], captured["handle"]

    def assert_confirmed_dead(handle: int, expected_exit: int = 1) -> None:
        assert _wait_handle_dead(handle, timeout=5.0), "suspended child did not terminate"
        assert _handle_exit_code(handle) == expected_exit

    # Case 1: create_job fails.
    monkeypatch.setattr(ProcessTreeManager, "create_job", lambda self, name=None: False)
    pid1, handle1 = run_expect_failclosed()
    try:
        assert_confirmed_dead(handle1)
    finally:
        _KERNEL32.CloseHandle(handle1)

    # Case 2: create_job reports success but leaves manager inactive, so
    # assign_process legitimately refuses -> same fail-closed path.
    monkeypatch.setattr(ProcessTreeManager, "create_job", lambda self, name=None: True)
    pid2, handle2 = run_expect_failclosed()
    try:
        assert_confirmed_dead(handle2)
    finally:
        _KERNEL32.CloseHandle(handle2)

    # Case 3: TerminateProcess itself fails -> distinct WARNING surfaced;
    # child was not resumed (still suspended-alive), then cleaned up through
    # the callback-retained handle.
    monkeypatch.setattr(ProcessTreeManager, "create_job", lambda self, name=None: False)
    monkeypatch.setattr(win32process, "TerminateProcess", lambda handle, code: False)
    captured3: dict[str, int] = {}

    def pid_callback3(pid: int) -> None:
        handle = _KERNEL32.OpenProcess(
            _PROCESS_TERMINATE | _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION,
            False,
            pid,
        )
        assert handle, f"callback OpenProcess failed pid={pid}"
        captured3["pid"] = pid
        captured3["handle"] = int(handle)

    try:
        with pytest.raises(subprocess.SubprocessError, match="cleanup may have failed"):
            run_with_job_object(
                cmd, timeout=10, capture_output=True, text=True, pid_callback=pid_callback3
            )
        handle3 = captured3["handle"]
        assert _handle_alive(handle3), "child should be suspended-alive after failed cleanup (not resumed)"
        assert resume_calls == [], "ResumeThread must not be called on containment failure"
        assert _KERNEL32.TerminateProcess(handle3, 1), "callback-handle TerminateProcess failed"
        assert_confirmed_dead(handle3)
    finally:
        # Unconditional cleanup of the deliberately suspended test child,
        # whatever happened above (including a changed error message).
        handle3 = captured3.get("handle")
        if handle3 is not None:
            try:
                if _handle_alive(handle3):
                    _KERNEL32.TerminateProcess(handle3, 1)
                    _wait_handle_dead(handle3, timeout=5.0)
            except Exception:
                pass
            finally:
                _KERNEL32.CloseHandle(handle3)
    assert resume_calls == [], "ResumeThread called on a containment-failure path"
    print(
        f"MB3-EVIDENCE-FAILCLOSED create_failure=dead pid={pid1} "
        f"assign_failure=dead pid={pid2} terminate_failure=surfaced pid={captured3['pid']} resume_calls=0"
    )


@requires_win32
def test_mb3_unrelated_same_exe_process_rejected_as_observation_target() -> None:
    """A same-executable process that is NOT in the operation Job Object
    must be rejected by _open_verified_handle (no ownership, no handle)."""
    import win32api
    import win32con

    from freecad_mcp.freecad_bridge.process_tree import ProcessTreeManager

    job = ProcessTreeManager()
    assert job.create_job()
    sleeper = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        with pytest.raises(AssertionError, match="NOT a member"):
            _open_verified_handle(sleeper.pid, Path(sys.executable).name, job)
        # After genuine assignment to the job, ownership verifies.
        assign_handle = win32api.OpenProcess(
            win32con.PROCESS_TERMINATE | win32con.PROCESS_SET_QUOTA, False, sleeper.pid
        )
        try:
            assert job.assign_process(assign_handle)
        finally:
            win32api.CloseHandle(assign_handle)
        handle = _open_verified_handle(sleeper.pid, Path(sys.executable).name, job)
        try:
            assert _handle_alive(handle)
        finally:
            assert _KERNEL32 is not None
            _KERNEL32.CloseHandle(handle)
        print(f"MB3-EVIDENCE-OWNERSHIP unrelated_rejected=True member_accepted pid={sleeper.pid}")
    finally:
        job.terminate(exit_code=1)
        job.close()
        if sleeper.poll() is None:
            sleeper.wait(timeout=10)


@requires_live_bridge
def test_mb3_bridge_containment_failure_is_bridge_error(tmp_path: Path, monkeypatch) -> None:
    """Bridge.run translates a managed-launch containment failure into
    FreeCadExecutionError and cleans the registry entry."""
    from freecad_mcp.freecad_bridge.errors import FreeCadExecutionError
    from freecad_mcp.freecad_bridge.process_tree import ProcessTreeManager

    bridge = _make_bridge(tmp_path)
    monkeypatch.setattr(ProcessTreeManager, "create_job", lambda self, name=None: False)
    request_id = f"mb3-contain-{uuid.uuid4().hex[:12]}"
    with pytest.raises(FreeCadExecutionError, match="launch failed"):
        bridge.run(
            "mb3_test_sleep",
            {
                "evidence_path": str(tmp_path / "evidence.json"),
                "sleep_seconds": 5,
                "descendant_exe": _descendant_exe(),
            },
            request_id=request_id,
        )
    assert _registry_entry(request_id) is None
    print("MB3-EVIDENCE-BRIDGE-ERROR containment_failure=FreeCadExecutionError registry_clean=True")
