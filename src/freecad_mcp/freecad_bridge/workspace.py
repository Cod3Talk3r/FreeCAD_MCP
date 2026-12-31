"""Workspace and document locking for freecad-mcp.

Provides safe cross-process document isolation for the MCP server:
- Controlled workspace directory management
- Document ID validation (safe filenames, path-traversal resistant)
- Exclusive cross-process locking with PID-liveness detection
- Atomic save (temp + os.replace) to prevent partial writes
- Metadata sidecar for revision tracking (increment on successful save)

The lock implementation uses ctypes OpenProcess on Windows for reliable
process-liveness checks (os.kill(pid,0) is not dependable on Windows).
On other platforms, os.kill(pid, 0) is used as a best-effort check.

The module must import without FreeCAD installed.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from freecad_mcp.freecad_bridge.errors import FreeCadLockError

# ---------------------------------------------------------------------------
# Windows PID-liveness detection (ctypes)
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    import ctypes as _ct

    _KERNEL32 = _ct.windll.kernel32
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _STILL_ACTIVE = 259
    _ERROR_INVALID_PARAMETER = 87
else:
    _KERNEL32 = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Document-ID validation
# ---------------------------------------------------------------------------

RESERVED_WINDOWS_NAMES = frozenset({
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
})


def validate_document_id(document_id: str) -> str:
    """Validate and normalise a document ID for use as a filename.

    Rules (all must pass; otherwise ValueError is raised):

    - Non-empty string after stripping.
    - Length <= 64 characters.
    - May contain only ASCII letters, digits, ``.``, ``_``, and ``-``.
    - Must not begin or end with a period (``.``).
    - Must not contain path separators or ``..`` components.
    - The basename (after splitting on ``.``) must not be a reserved
      Windows name (case-insensitive): CON, PRN, AUX, NUL, COM1..9, LPT1..9.
    - After any normalisation, the result must still be non-empty.

    Returns the validated, normalised document ID (lower-cased for the
    basename portion, interior periods and separators preserved).

    Raises:
        ValueError: If *document_id* fails any rule.
    """
    if not isinstance(document_id, str):
        raise ValueError(f"document_id must be str (got {type(document_id).__name__})")

    stripped = document_id.strip()
    if not stripped:
        raise ValueError("document_id must be non-empty after stripping")

    if len(stripped) > 64:
        raise ValueError(f"document_id too long ({len(stripped)} max 64)")

    # Allowed characters: ASCII letter, digit, dot, underscore, hyphen
    for ch in stripped:
        if not (ch.isalnum() or ch in ".-_"):
            raise ValueError(
                f"document_id may contain only ASCII letters, digits, '.', '_', '-'. "
                f"Found: {ch!r}"
            )

    # No leading/trailing period
    if stripped.startswith(".") or stripped.endswith("."):
        raise ValueError("document_id must not begin or end with '.'")

    # No path separators or ".." components
    if "/" in stripped or "\\" in stripped:
        raise ValueError("document_id must not contain path separators '/' or '\\'")

    # Check for ".." as a component
    parts = stripped.split(".")
    if ".." in parts:  # defensive; the char check already blocks embedded '/'
        raise ValueError("document_id must not contain '..'")

    # Basename check against reserved Windows names
    basename = stripped.split(".")[0]  # text before first dot is the "name"
    if basename.upper() in RESERVED_WINDOWS_NAMES:
        raise ValueError(
            f"document_id basename '{basename}' is a reserved Windows name."
        )

    # Normalise: lower-case the basename portion, preserve interior structure
    # E.g. "MyBox" -> "mybox", but "My.Box" stays "my.box"
    if "." in stripped:
        head, _, tail = stripped.partition(".")
        head = head.lower()
        rest = tail  # keep the rest as-is (including any inner dots/hyphens)
        # Re-assemble: lowercased head + "." + rest
        normalised = head + "." + rest if head else rest
    else:
        normalised = stripped.lower()

    if not normalised:
        raise ValueError("document_id normalised to empty string")

    return normalised


# ---------------------------------------------------------------------------
# Workspace management
# ---------------------------------------------------------------------------

DEFAULT_WORKSPACE = "freecad-mcp-workspace"
WORKSPACE_ENV = "FREECAD_MCP_WORKSPACE"


@dataclass(frozen=True, slots=True)
class Workspace:
    """A controlled workspace directory for freecad-mcp documents.

    All documents live under this directory.  Document IDs are validated
    and sanitised so that the resulting file paths never escape the workspace.

    Attributes:
        root: Absolute path to the workspace root directory.  Created if it
            does not exist when the :class:`Workspace` is constructed (via
            :func:`from_env` or manually).
        env_prefix: Environment-variable prefix used by :func:`from_env`.
    """

    root: Path

    def __post_init__(self) -> None:
        """Coerce a string root to :class:`Path` so path helpers always work."""
        if not isinstance(self.root, Path):
            object.__setattr__(self, "root", Path(self.root))

    # ------------------------------------------------------------------
    # Path helpers
    # ------------------------------------------------------------------

    def document_path(self, document_id: str) -> Path:
        """Return the ``.fcstd`` file path for *document_id* inside this workspace."""
        return self.root / f"{document_id}.fcstd"

    def lock_path(self, document_id: str) -> Path:
        """Return the lock-file path for *document_id* inside this workspace."""
        return self.root / f"{document_id}.lock"

    def meta_path(self, document_id: str) -> Path:
        """Return the metadata side-car path for *document_id* inside this workspace."""
        return self.root / f"{document_id}.meta.json"

    # ------------------------------------------------------------------
    # Factory from environment
    # ------------------------------------------------------------------

    @classmethod
    def from_env(cls) -> Workspace:
        """Build a :class:`Workspace` from the ``FREECAD_MCP_WORKSPACE`` env var.

        Falls back to the project-default ``freecad-mcp-workspace`` relative
        to the current working directory.
        """
        raw = os.environ.get(WORKSPACE_ENV)
        if raw:
            root = Path(raw).resolve()
        else:
            root = Path.cwd() / DEFAULT_WORKSPACE
        return cls(root=root)

    # ------------------------------------------------------------------
    # Ensure the workspace root exists
    # ------------------------------------------------------------------

    def ensure_exists(self) -> None:
        """Create the workspace root directory if it does not exist."""
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RuntimeError(f"Could not create workspace root {self.root}: {exc}") from exc


# ---------------------------------------------------------------------------
# Cross-process locking
# ---------------------------------------------------------------------------

#: Result of a :func:`try_acquire_lock` call.
LockStatus = dict[str, Any]


def _is_process_alive_windows(pid: int) -> bool:
    """Check whether a Windows process ID is still alive using ctypes.

    Returns ``True`` if the process exists and is running (STILL_ACTIVE),
    ``False`` if it has exited or the PID is invalid.
    """
    if _KERNEL32 is None:
        return True  # non-Windows fallback
    try:
        h = _KERNEL32.OpenProcess(
            _PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if h == 0:
            # A vanished PID yields ERROR_INVALID_PARAMETER. Access denied
            # and all other failures still mean "possibly alive".
            return _KERNEL32.GetLastError() != _ERROR_INVALID_PARAMETER
        ec = _ct.c_ulong()
        success = _KERNEL32.GetExitCodeProcess(h, _ct.byref(ec))
        _KERNEL32.CloseHandle(h)
        if not success:
            return True  # conservative
        return ec.value == _STILL_ACTIVE
    except Exception:
        return True  # conservative on any error


def _is_process_alive_unix(pid: int) -> bool:
    """Check whether a Unix process ID is still alive using os.kill(pid, 0).

    Returns ``True`` if the process exists, ``False`` if it does not
    (OSError with errno ESRCH).
    """
    import os as _os
    try:
        _os.kill(pid, 0)  # signal 0 is just a liveness check
        return True
    except OSError:
        return False


def _is_process_alive(pid: int) -> bool:
    """Cross-platform process-liveness check.

    On Windows uses ctypes ``OpenProcess`` + ``GetExitCodeProcess``.
    On other platforms uses ``os.kill(pid, 0)``.
    """
    if sys.platform == "win32":
        return _is_process_alive_windows(pid)
    return _is_process_alive_unix(pid)


def _reclaim_dead_lock(lock_path: Path, recorded_pid: int, pid: int) -> bool:
    """Reclaim only the same stale file, with one reclaimer at a time."""
    try:
        with lock_path.open("r+", encoding="utf-8") as handle:
            if sys.platform == "win32":
                import msvcrt

                # Lock a byte beyond the JSON so ordinary readers can still
                # inspect ownership. Closing the handle releases the guard.
                handle.seek(1 << 30)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                handle.seek(0)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

            if not os.path.samestat(os.fstat(handle.fileno()), lock_path.stat()):
                return False
            data = json.load(handle)
            if data.get("owner_pid") != recorded_pid or _is_process_alive(recorded_pid):
                return False
            data.update(owner_pid=pid, created_at=datetime.now(timezone.utc).isoformat(), reclaimed=True)
            handle.seek(0)
            json.dump(data, handle, indent=2)
            handle.truncate()
            return True
    except (OSError, ValueError):
        # A concurrent reclaimer, a disappeared file, or invalid contents
        # must never grant ownership to this contender.
        return False


def try_acquire_lock(
    lock_path: Path,
    *,
    pid: int,
    timeout_seconds: float = 30.0,
) -> LockStatus:
    """Try to acquire an exclusive lock on *lock_path*.

    The lock file contains JSON: ``{"document_id": "...", "owner_pid": N,
    "created_at": "ISO-8601", "purpose": "modeling_operation"}``.

    Behavior:

    1. If the lock file does **not** exist → create it atomically with
       ``os.open(..., O_CREAT | O_EXCL)`` and return ``{"status": "acquired", "lock": ...}``.

    2. If the lock file **exists** → read it and check the owner PID:

       a. If the recorded PID matches *pid* (the caller already owns it)
          → update ``created_at`` to now and return ``{"status": "reacquired"}``.

       b. If the recorded PID is different → check whether that owner PID
          is still alive using :func:`_is_process_alive`:

          - If the owner is **still alive** → return
            ``{"status": "locked", "owner_pid": recorded_pid,
            "lock_file": str(lock_path), "error": "document locked by alive process"}``.
            **Do not** reclaim the lock based on age alone; fail safely.

          - If the owner is **dead** (PID reclaimed) → **reclaim** the lock:
            overwrite the file with the caller's PID and return
            ``{"status": "acquired", "lock": ...}``.

    3. If the lock file is malformed (unparseable JSON) → return
       ``{"status": "error", "error": "lock file malformed", "lock_file": str(lock_path)}``.
       Do **not** attempt to reclaim; ownership is uncertain.

    The returned ``"lock"`` dict contains the lock-file path and the JSON
    content that was written, so the caller can later call
    :func:`release_lock`.

    Args:
        lock_path: Absolute or relative path to the lock file.
        pid: The caller's process ID (typically ``os.getpid()``).
        timeout_seconds: Ignored for this implementation (kept for API
            compatibility with possible future async semantics).

    Returns:
        A ``LockStatus`` dict as described above.
    """
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    # Attempt exclusive creation first
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(
                {
                    "document_id": str(lock_path.parent.name if lock_path.parent.name else ""),
                    "owner_pid": pid,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "purpose": "freecad-mcp-modeling-operation",
                },
                fh,
            )
        return {"status": "acquired", "lock": {"path": str(lock_path), "written": True}}
    except FileExistsError:
        pass  # lock already exists; fall through to read-and-check
    except OSError as exc:
        return {"status": "error", "error": f"could not create lock file: {exc}", "lock_file": str(lock_path)}

    # Lock file exists — read and check
    try:
        raw = lock_path.read_text(encoding="utf-8")
        lock_data = json.loads(raw)
    except (OSError, json.JSONDecodeError) as exc:
        return {
            "status": "error",
            "error": f"lock file malformed: {exc}",
            "lock_file": str(lock_path),
        }

    # Validate structure
    recorded_pid = lock_data.get("owner_pid")
    if recorded_pid is None:
        return {
            "status": "error",
            "error": "lock file missing 'owner_pid'",
            "lock_file": str(lock_path),
        }

    # Case 1: caller already owns the lock
    if recorded_pid == pid:
        # Update creation timestamp so the lock isn't stale due to age alone
        lock_data["created_at"] = datetime.now(timezone.utc).isoformat()
        try:
            lock_path.write_text(json.dumps(lock_data, indent=2), encoding="utf-8")
        except OSError:
            pass
        return {"status": "reacquired", "lock": {"path": str(lock_path), "written": True}}

    # Case 2: different owner — check liveness
    owner_alive = _is_process_alive(int(recorded_pid))

    if owner_alive:
        # Owner may still be alive → fail safely, never reclaim based on age
        return {
            "status": "locked",
            "owner_pid": int(recorded_pid),
            "lock_file": str(lock_path),
            "error": "document locked by alive process; fail safely",
        }

    # Case 3: owner is dead → reclaim the lock
    if not _reclaim_dead_lock(lock_path, int(recorded_pid), pid):
        return {
            "status": "locked",
            "error": "document lock changed or could not be reclaimed safely",
            "lock_file": str(lock_path),
        }
    return {"status": "acquired", "lock": {"path": str(lock_path), "written": True, "reclaimed": True}}


def release_lock(lock_path: Path, pid: int) -> bool:
    """Release a lock previously acquired via :func:`try_acquire_lock`.

    Returns ``True`` if the lock file was deleted (we owned it), ``False``
    otherwise (e.g. lock was already gone, or we did not own it).
    """
    try:
        if not lock_path.is_file():
            return False
        try:
            data = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        if data.get("owner_pid") != pid:
            # Not our lock — do not delete; another process may be waiting
            return False
        lock_path.unlink(missing_ok=True)
        return True
    except OSError:
        return False


@contextmanager
def held_document_lock(lock_path: Path, pid: int, *, timeout_seconds: float = 30.0):
    """Acquire a cross-process document lock and guarantee its release.

    Wraps :func:`try_acquire_lock` and releases the lock in a ``finally`` block,
    so the lock can never be left behind by an early return, an exception, or a
    cancelled operation inside the guarded block.  Fail-safe semantics are
    preserved: a lock owned by another live process is never reclaimed based on
    age alone; the caller either acquires it or receives a
    :class:`FreeCadLockError`.

    Args:
        lock_path: Path to the document lock file.
        pid: The caller's process ID (typically ``os.getpid()``).
        timeout_seconds: Maximum seconds to wait for lock acquisition.

    Yields:
        The :func:`try_acquire_lock` ``LockStatus`` dict.

    Raises:
        FreeCadLockError: If the lock could not be acquired.
    """
    status = try_acquire_lock(lock_path, pid=pid, timeout_seconds=timeout_seconds)
    if status.get("status") not in ("acquired", "reacquired"):
        raise FreeCadLockError(
            f"could not acquire document lock: {status.get('error', 'lock failed')}"
        )
    try:
        yield status
    finally:
        # Best-effort release: never mask the guarded block's outcome with a
        # cleanup failure, and never leave the lock held on any exit path.
        try:
            release_lock(lock_path, pid)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Atomic save helper
# ---------------------------------------------------------------------------

def atomic_save(target_path: Path, write_content) -> Path:
    """Write *write_content* to *target_path* atomically.

    The content is first written to a temporary file in the same directory
    (guaranteed same filesystem for ``os.replace``), then ``os.replace`` is
    used to atomically swap the temp file into the target position.

    This ensures that readers never see a partially-written file: they will
    see either the old content or the new content, never an intermediate
    state.

    After the replace, the temporary file is removed (by ``os.replace``; the
    OS deletes the old directory entry).

    Args:
        target_path: The final destination path (will be created/overwritten).
        write_content: A callable ``(temp_path: Path) -> None`` that writes
            content to the temporary path.  It receives a ``Path`` pointing
            to a temp file in the same directory as *target_path*.

    Returns:
        *target_path* (for convenience).

    Raises:
        RuntimeError: If the atomic replace fails.
    """
    target_path.parent.mkdir(parents=True, exist_ok=True)
    # Generate a unique temp name using PID + timestamp to avoid collisions.
    # Keep a .fcstd suffix: FreeCAD's saveAs appends .FCStd to names without it.
    tmp_name = f".fcstd.tmp_{os.getpid()}_{int(time.time() * 1000)}.fcstd"
    tmp_path = target_path.parent / tmp_name

    try:
        write_content(tmp_path)
        # os.replace is atomic on the same filesystem
        os.replace(str(tmp_path), str(target_path))
        return target_path
    except BaseException:
        # Clean up temp file if it still exists
        try:
            if tmp_path.is_file():
                tmp_path.unlink()
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Metadata side-car (revision tracking)
# ---------------------------------------------------------------------------

_META_SCHEMA: dict[str, Any] = {
    "revision": 0,
    "created_at": None,  # ISO-8601 string or None
    "last_saved_at": None,  # ISO-8601 string or None
    "last_modified_at": None,  # ISO-8601 string or None
    "document_id": None,
    "notes": "",  # free-form string for human notes
}


def read_meta(meta_path: Path) -> dict[str, Any]:
    """Read the metadata side-car from *meta_path*.

    Returns a dict conforming to ``_META_SCHEMA``.  If the file does not
    exist or contains invalid JSON, a default schema dict is returned so
    that callers can always rely on the presence of the ``"revision"`` key.
    """
    if not meta_path.is_file():
        return _META_SCHEMA.copy()

    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return _META_SCHEMA.copy()
        # Ensure required keys exist
        result = _META_SCHEMA.copy()
        result.update(data)
        return result
    except (json.JSONDecodeError, OSError):
        return _META_SCHEMA.copy()


def write_meta(meta_path: Path, meta: dict[str, Any]) -> None:
    """Write the metadata side-car *meta* to *meta_path*.

    The dict is first validated against the presence of required keys
    (``"revision"``).  Missing keys are filled from the default schema.
    """
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    # Ensure required keys
    result = _META_SCHEMA.copy()
    result.update(meta)
    try:
        meta_path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    except OSError as exc:
        raise RuntimeError(f"Could not write metadata to {meta_path}: {exc}") from exc


def save_document_pair(artifact: Path, sidecar: Path, writer, metadata: dict[str, Any]) -> None:
    """Publish an existing document and its revision under the caller's lock.

    Restores both files on exceptions; not a crash-durable transaction.
    Recovery files are retained and named in the error if rollback fails.
    """
    import shutil
    import tempfile

    staging = Path(tempfile.mkdtemp(prefix='.document-save-', dir=artifact.parent))
    old_artifact, old_meta = staging / 'original.fcstd', staging / 'original.json'
    new_artifact, new_meta = staging / 'new.fcstd', staging / 'new.json'
    retain = False
    try:
        shutil.copy2(artifact, old_artifact)
        had_meta = sidecar.exists()
        if had_meta:
            shutil.copy2(sidecar, old_meta)
        writer(new_artifact)
        write_meta(new_meta, metadata)
        try:
            os.replace(new_artifact, artifact)
            os.replace(new_meta, sidecar)
        except BaseException as exc:
            failures = []
            for staged, backup, target, existed in (
                (new_artifact, old_artifact, artifact, True),
                (new_meta, old_meta, sidecar, had_meta),
            ):
                if staged.exists():
                    continue
                try:
                    if existed:
                        restore = staging / (backup.name + '.restore')
                        shutil.copy2(backup, restore)
                        os.replace(restore, target)
                    else:
                        target.unlink(missing_ok=True)
                except Exception as recovery_error:
                    failures.append(f'{target}: {recovery_error}')
            if failures:
                retain = True
                raise RuntimeError(f'Publish failed: {exc}; rollback failed: {failures}; recovery files: {staging}') from exc
            raise
    finally:
        if not retain:
            shutil.rmtree(staging, ignore_errors=True)


def meta_status(meta_path: Path) -> str:
    """Return the state of the metadata side-car.

    Returns one of:
      - "missing": no metadata file exists
      - "malformed": file exists but contains invalid JSON or lacks essential keys
      - "valid": file exists and contains valid metadata with a revision field
    """
    if not meta_path.is_file():
        return "missing"
    try:
        data = json.loads(meta_path.read_text(encoding="utf-8"))
        if "revision" in data and isinstance(data["revision"], (int, float)):
            return "valid"
        else:
            return "malformed"
    except (json.JSONDecodeError, OSError):
        return "malformed"


# ---------------------------------------------------------------------------
# Revision snapshots
# ---------------------------------------------------------------------------

#: Name of the snapshots subdirectory inside each workspace root.
SNAPSHOT_SUBDIR = "snapshots"

#: Maximum number of snapshots retained per document.  When a new snapshot
#: would exceed this limit, the oldest (lowest revision) is deleted.
MAX_SNAPSHOTS_PER_DOCUMENT = 10


def snapshots_dir(workspace: Workspace) -> Path:
    """Return the snapshots subdirectory path for *workspace*.

    Snapshots live inside the configured workspace so that they are backed up
    and cleaned up together with the document artifacts.
    """
    return workspace.root / SNAPSHOT_SUBDIR


def snapshot_path(workspace: Workspace, document_id: str, revision: int) -> Path:
    """Return the snapshot .fcstd path for *document_id* at *revision*.

    Naming convention: ``<document_id>.r<revision>.fcstd``
    """
    return snapshots_dir(workspace) / f"{document_id}.r{revision}.fcstd"


def snapshot_meta_path(workspace: Workspace, document_id: str, revision: int) -> Path:
    """Return the snapshot metadata sidecar path for *document_id* at *revision*.

    Naming convention: ``<document_id>.r<revision>.meta.json``
    """
    return snapshots_dir(workspace) / f"{document_id}.r{revision}.meta.json"


def list_snapshots(workspace: Workspace, document_id: str) -> list[dict[str, Any]]:
    """List all snapshots for *document_id* with basic metadata.

    Returns a list of dicts, each with:
      - ``document_id``: the document identifier
      - ``revision``: the snapshot revision number
      - ``snapshot_path``: path to the snapshot .fcstd file
      - ``meta_path``: path to the snapshot metadata sidecar
      - ``created_at``: ISO-8601 timestamp or None
      - ``revision_from_meta``: revision recorded in the snapshot meta sidecar

    Sorted by revision ascending (oldest first).
    """
    snaps_dir = snapshots_dir(workspace)
    if not snaps_dir.is_dir():
        return []

    snapshots: list[dict[str, Any]] = []
    prefix = f"{document_id}.r"
    suffix = ".fcstd"
    for fcstd_path in snaps_dir.glob(f"{prefix}*{suffix}"):
        stem = fcstd_path.stem  # e.g. "mydoc.r3"
        # Parse revision from "mydoc.r3" -> "3"
        if not stem.startswith(prefix):
            continue
        rev_part = stem[len(prefix):]
        try:
            revision = int(rev_part)
        except ValueError:
            continue

        meta_path = snapshot_meta_path(workspace, document_id, revision)
        meta = read_meta(meta_path) if meta_path.is_file() else {}

        snapshots.append(
            {
                "document_id": document_id,
                "revision": revision,
                "snapshot_path": str(fcstd_path),
                "meta_path": str(meta_path),
                "created_at": meta.get("created_at"),
                "revision_from_meta": meta.get("revision"),
            }
        )

    snapshots.sort(key=lambda s: s["revision"])
    return snapshots


def create_snapshot(
    workspace: Workspace,
    document_id: str,
    revision: int,
    pid: int | None = None,
) -> dict[str, Any]:
    """Create a snapshot of *document_id* at *revision*.

    Copies the current ``.fcstd`` artifact and its metadata sidecar to the
    snapshots directory.  The snapshot is created atomically so that a
    failure never leaves a partial snapshot behind and never compromises
    the current document artifact.

    Enforces the retention policy: keeps at most
    :data:`MAX_SNAPSHOTS_PER_DOCUMENT` snapshots per document, deleting the
    oldest (lowest revision) when the limit is exceeded.

    Returns a dict with snapshot info (``ok: True``) or an error dict
    (``ok: False``).
    """
    pid = pid or os.getpid()
    snaps_dir = snapshots_dir(workspace)
    snaps_dir.mkdir(parents=True, exist_ok=True)

    fcstd_src = workspace.document_path(document_id)
    if not fcstd_src.is_file():
        return {
            "ok": False,
            "error": (
                f"document '{document_id}' not found at {fcstd_src}; "
                f"save the document first"
            ),
        }

    # Read current meta for the snapshot sidecar
    meta_src = workspace.meta_path(document_id)
    meta = read_meta(meta_src) if meta_src.is_file() else {}

    dst_fcstd = snapshot_path(workspace, document_id, revision)
    dst_meta = snapshot_meta_path(workspace, document_id, revision)

    def _write_tmp(tmp_path: Path) -> None:
        # Copy the current .fcstd content to the temp file atomically.
        src_bytes = fcstd_src.read_bytes()
        tmp_path.write_bytes(src_bytes)

    try:
        # Atomic save of the snapshot .fcstd (temp + os.replace).
        atomic_save(dst_fcstd, _write_tmp)

        # Write snapshot metadata sidecar.
        snapshot_meta: dict[str, Any] = {
            "revision": revision,
            "document_id": document_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_revision": meta.get("revision"),
            "source_last_saved_at": meta.get("last_saved_at"),
        }
        write_meta(dst_meta, snapshot_meta)
    except BaseException:
        # Clean up any partial snapshot files so a failure leaves no residue.
        for p in (dst_fcstd, dst_meta):
            try:
                if p.is_file():
                    p.unlink()
            except OSError:
                pass
        raise

    # Enforce retention policy: delete oldest snapshots if over the limit.
    existing = list_snapshots(workspace, document_id)
    if len(existing) > MAX_SNAPSHOTS_PER_DOCUMENT:
        # ``existing`` is sorted ascending by revision; delete the oldest.
        excess = len(existing) - MAX_SNAPSHOTS_PER_DOCUMENT
        for snap in existing[:excess]:
            old_fcstd = snapshot_path(workspace, document_id, snap["revision"])
            old_meta = snapshot_meta_path(workspace, document_id, snap["revision"])
            for p in (old_fcstd, old_meta):
                try:
                    if p.is_file():
                        p.unlink()
                except OSError:
                    pass

    return {
        "ok": True,
        "document_id": document_id,
        "revision": revision,
        "snapshot_path": str(dst_fcstd),
        "meta_path": str(dst_meta),
    }


def restore_snapshot(
    workspace: Workspace,
    document_id: str,
    revision: int,
    pid: int | None = None,
) -> dict[str, Any]:
    """Restore *document_id* from the snapshot at *revision*.

    Before replacing the current document, preserves its current state as a
    preservation snapshot (best-effort).  The current ``.fcstd`` artifact and
    its metadata sidecar are then atomically replaced with the snapshot's
    copies.  Revision metadata is updated to a new revision (previous + 1) to
    avoid silently reusing an old revision number.

    The caller is responsible for validating the restored document (e.g. via
    ``validate_reopen``) and rolling back using the preservation snapshot if
    validation fails.

    Safety: a failed atomic replace leaves the current document intact.

    Returns a dict with restoration info (``ok: True``) or an error dict
    (``ok: False``).
    """
    pid = pid or os.getpid()

    # Find the target snapshot
    snapshot_fcstd = snapshot_path(workspace, document_id, revision)
    snapshot_meta = snapshot_meta_path(workspace, document_id, revision)

    if not snapshot_fcstd.is_file():
        return {
            "ok": False,
            "error": (
                f"snapshot at revision {revision} not found for document "
                f"'{document_id}'"
            ),
        }
    if not snapshot_meta.is_file():
        return {
            "ok": False,
            "error": (
                f"snapshot metadata at revision {revision} not found for "
                f"document '{document_id}'"
            ),
        }

    fcstd_src = workspace.document_path(document_id)
    meta_src = workspace.meta_path(document_id)

    # Read current meta for previous revision
    current_meta = read_meta(meta_src) if meta_src.is_file() else {}
    previous_revision = current_meta.get("revision", 0)

    # Preserve current state as a preservation snapshot (best-effort).
    # Never block a restore because preservation failed.
    preservation_snapshot: dict[str, Any] | None = None
    if fcstd_src.is_file():
        try:
            preservation_result = create_snapshot(
                workspace, document_id, previous_revision, pid=pid
            )
            if preservation_result.get("ok"):
                preservation_snapshot = preservation_result
        except Exception:
            pass

    # Atomic replace current .fcstd with snapshot .fcstd.
    def _write_fcstd_tmp(tmp_path: Path) -> None:
        tmp_path.write_bytes(snapshot_fcstd.read_bytes())

    try:
        atomic_save(fcstd_src, _write_fcstd_tmp)
    except Exception as exc:
        return {
            "ok": False,
            "error": f"failed to restore document: {exc}",
        }

    # Replace current meta with snapshot-derived meta at a new revision.
    try:
        snapshot_meta_data = read_meta(snapshot_meta)
        new_meta: dict[str, Any] = {
            "revision": previous_revision + 1,
            "document_id": document_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "restored_from_revision": revision,
            "restored_from_snapshot": True,
            "source_revision": snapshot_meta_data.get("revision"),
            "source_last_saved_at": snapshot_meta_data.get("last_saved_at"),
        }
        write_meta(meta_src, new_meta)
    except Exception as exc:
        return {
            "ok": False,
            "error": f"failed to write metadata after restore: {exc}",
        }

    return {
        "ok": True,
        "document_id": document_id,
        "previous_revision": previous_revision,
        "restored_revision": previous_revision + 1,
        "snapshot_revision": revision,
        "restored_from_snapshot": True,
        "snapshot_path": str(snapshot_fcstd),
        "preservation_snapshot": preservation_snapshot,
    }


# ---------------------------------------------------------------------------
# FEM artifact paths
# ---------------------------------------------------------------------------

FEM_SUBDIR = "fem"


def fem_dir(workspace: Workspace, document_id: str) -> Path:
    """Return the FEM artifact directory for *document_id*: ``<workspace>/fem/<document_id>/``."""
    return workspace.root / FEM_SUBDIR / document_id


def fem_meta_path(workspace: Workspace, document_id: str) -> Path:
    """Return the FEM meta sidecar path for *document_id*."""
    return fem_dir(workspace, document_id) / "meta.json"


def fem_brep_path(workspace: Workspace, document_id: str, generation: int) -> Path:
    """Return the FEM BREP artifact path for *document_id* at *generation*.

    Naming convention: ``brep.r<generation>.brep``.
    """
    return fem_dir(workspace, document_id) / f"brep.r{generation}.brep"


def fem_record_path(workspace: Workspace, document_id: str, generation: int) -> Path:
    """Return the FEM record artifact path for *document_id* at *generation*.

    Naming convention: ``record.r<generation>.json``.
    """
    return fem_dir(workspace, document_id) / f"record.r{generation}.json"


# ---------------------------------------------------------------------------
# High-level convenience: create-document workflow
# ---------------------------------------------------------------------------

def create_document(
    workspace: Workspace,
    *,
    document_id: str,
    pid: int | None = None,
) -> dict[str, Any]:
    """High-level helper: validate ID, acquire lock, create .fcstd, write meta.

    The caller (MCP tool handler) should:

    1. Validate *document_id* via ``workspace.validate_document_id``.
    2. Call :func:`try_acquire_lock` on the lock path.
    3. If acquired, run the FreeCAD operation (via the bridge).
    4. On success, call :func:`atomic_save` to write the .fcstd, then
       :func:`write_meta` to set revision to 1.
    5. Call :func:`release_lock`.

    This function orchestrates steps 1–2 and provides the return dict for
    the caller to decide on the next steps.

    Args:
        workspace: A :class:`Workspace` instance.
        document_id: The document identifier (will be validated).
        pid: Process ID for lock ownership.  Defaults to ``os.getpid()``.

    Returns:
        A dict with keys:
        - ``"status"``: one of ``"id_invalid"``, ``"lock_acquired"``,
          ``"lock_failed_alive"``, ``"lock_file_malformed"``.
        - ``"document_id"``: the (possibly normalised) ID.
        - ``"lock"``: the LockStatus dict from :func:`try_acquire_lock`.
        - ``"meta_before"``: the meta dict read before the operation.
    """
    pid = pid or os.getpid()

    # 1. Validate document ID
    try:
        normalised_id = validate_document_id(document_id)
    except ValueError as exc:
        return {
            "status": "id_invalid",
            "document_id": document_id,
            "error": str(exc),
            "lock": {"path": "", "written": False},
            "meta_before": _META_SCHEMA.copy(),
        }

    # 2. Acquire lock
    lock_path = workspace.lock_path(normalised_id)
    lock_status = try_acquire_lock(lock_path, pid=pid)

    # 3. Read existing meta (if any) before we proceed
    meta_before = read_meta(workspace.meta_path(normalised_id))

    return {
        "status": lock_status.get("status", "unknown"),
        "document_id": normalised_id,
        "lock": lock_status,
        "meta_before": meta_before,
    }
