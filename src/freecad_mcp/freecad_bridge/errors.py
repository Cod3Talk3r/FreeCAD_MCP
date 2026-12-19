"""Error types raised by the FreeCAD bridge.

All bridge failures derive from :class:`FreeCadBridgeError` so the MCP layer can
translate any of them into a structured, user-facing result instead of leaking a
traceback.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class FreeCadBridgeError(RuntimeError):
    """Base class for every FreeCAD bridge failure."""


class FreeCadNotFoundError(FreeCadBridgeError):
    """No usable FreeCAD console executable could be located."""


class FreeCadTimeoutError(FreeCadBridgeError):
    """FreeCAD did not finish an operation within the allotted time."""

    def __init__(self, message: str, *, timeout: float) -> None:
        super().__init__(message)
        self.timeout = timeout


class FreeCadExecutionError(FreeCadBridgeError):
    """FreeCAD ran but exited abnormally or produced no usable response.

    Carries the captured streams so callers can surface the real cause.
    """

    def __init__(
        self,
        message: str,
        *,
        returncode: int | None = None,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FreeCadResponseError(FreeCadBridgeError):
    """FreeCAD responded, but the response envelope was missing or malformed."""

    def __init__(
        self,
        message: str,
        *,
        request_id: str | None = None,
        stdout: str = "",
        stderr: str = "",
    ) -> None:
        super().__init__(message)
        self.request_id = request_id
        self.stdout = stdout
        self.stderr = stderr


def resolve_error_code(
    error: Mapping[str, Any] | None,
    envelope: Mapping[str, Any] | None = None,
) -> str | None:
    """Return the most specific structured error code for a failed operation.

    Prefers the code nested in ``error`` and falls back to a top-level
    ``error_code`` on the response envelope. Non-string values are ignored so
    malformed metadata cannot overwrite a valid code.
    """
    if isinstance(error, Mapping):
        code = error.get("error_code")
        if isinstance(code, str):
            return code
    if isinstance(envelope, Mapping):
        top = envelope.get("error_code")
        if isinstance(top, str):
            return top
    return None


class FreeCadOperationError(FreeCadBridgeError):
    """FreeCAD reported a structured failure for the requested operation."""

    def __init__(
        self,
        message: str,
        *,
        error_type: str = "Error",
        error_code: str | None = None,
        request_id: str | None = None,
        stage: str | None = None,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.error_code = error_code
        self.request_id = request_id
        self.stage = stage
        self.details = details


class FreeCadLockError(FreeCadBridgeError):
    """Could not acquire or release a cross-process document lock.

    Raised only when ownership cannot be determined safely or the lock is held
    by a process that may still be alive. Callers must fail safely and never
    reclaim a lock whose owner might still be running.
    """
