"""Validated configuration for the freecad-mcp server.

Configuration is read from environment variables so no machine-specific paths or
secrets are committed to the repository. Every value has a safe default, and this
module must import without FreeCAD installed.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

#: Prefix for all environment variables read by this project.
ENV_PREFIX = "FREECAD_MCP_"

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]

LOG_LEVELS: frozenset[str] = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})

DEFAULT_SERVER_NAME = "freecad-mcp"

#: Default per-operation timeout for the FreeCAD bridge, in seconds.
DEFAULT_FREECAD_TIMEOUT_SECONDS = 60.0
DEFAULT_DOCUMENT_QUEUE_TIMEOUT_SECONDS = 300.0

#: Default controlled workspace directory (relative to the server working
#: directory) in which all FreeCAD documents are stored.
DEFAULT_WORKSPACE = "freecad-mcp-workspace"

#: Environment variable / setting name for the controlled workspace directory.
WORKSPACE_ENV = "FREECAD_MCP_WORKSPACE"

#: Default per-operation timeout for the isolated Taiga-S1 runtime, in seconds.
#: The first call may include a Torch import and model load.
DEFAULT_TAIGA_TIMEOUT_SECONDS = 120.0
DEFAULT_TAIGA_BUILD_TIMEOUT_SECONDS = 120.0

#: Default per-episode timeout for the isolated Taiga-S1 native episode runtime,
#: in seconds.  One episode includes a model load plus a ``freecadcmd`` worker
#: spawn plus the native ``run_episodes`` loop.
DEFAULT_TAIGA_EPISODE_TIMEOUT_SECONDS = 300.0

#: Default device passed to Taiga's model loader.
DEFAULT_TAIGA_DEVICE = "cpu"

#: Default location of the Taiga-S1 source repository.  The FreeCAD child
#: process needs ``freecad_s1`` importable; this is the repository root that
#: contains the ``freecad_s1`` package.  ``None`` means Taiga build is not
#: configured; the server never falls back to another location.
DEFAULT_TAIGA_SOURCE: str | None = None


@dataclass(frozen=True, slots=True)
class Settings:
    """Runtime settings for the MCP server.

    Attributes:
        server_name: Name advertised to MCP clients.
        log_level: Logging level name.
        freecad_executable: Optional path to the FreeCAD console executable
            (``freecadcmd`` / ``FreeCADCmd``). ``None`` means "auto-discover".
            Kept as an override only; no machine-specific path is ever hard-coded.
        freecad_timeout_seconds: Maximum time to wait for one FreeCAD operation
            before it is aborted.
        taiga_python: Optional path to the Python interpreter that contains
            Taiga-S1 and its dependencies. ``None`` means Taiga is not
            configured; the server never falls back to another interpreter.
        taiga_timeout_seconds: Maximum time for one isolated Taiga operation.
        taiga_model: Optional local model directory for Taiga-S1. Scoring
            requires it; the server never downloads a model implicitly.
        taiga_device: Device string passed to Taiga's model loader.
        taiga_source: Optional path to the Taiga-S1 source repository root
            (the directory that contains the ``freecad_s1`` package).  The
            FreeCAD child process needs this importable.  ``None`` means Taiga
            build is not configured.
    """

    server_name: str = DEFAULT_SERVER_NAME
    log_level: LogLevel = "INFO"
    freecad_executable: str | None = None
    freecad_timeout_seconds: float = DEFAULT_FREECAD_TIMEOUT_SECONDS
    workspace: str = DEFAULT_WORKSPACE
    taiga_python: str | None = None
    taiga_timeout_seconds: float = DEFAULT_TAIGA_TIMEOUT_SECONDS
    taiga_build_timeout_seconds: float = DEFAULT_TAIGA_BUILD_TIMEOUT_SECONDS
    taiga_episode_timeout_seconds: float = DEFAULT_TAIGA_EPISODE_TIMEOUT_SECONDS
    taiga_model: str | None = None
    taiga_device: str = DEFAULT_TAIGA_DEVICE
    taiga_source: str | None = DEFAULT_TAIGA_SOURCE
    document_queue_timeout_seconds: float = DEFAULT_DOCUMENT_QUEUE_TIMEOUT_SECONDS


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    """Build :class:`Settings` from environment variables.

    Args:
        environ: Mapping to read from. Defaults to :data:`os.environ`. Passing a
            mapping explicitly makes the function easy to test.

    Raises:
        ValueError: If a provided value is invalid (for example an unknown log
            level). Failing fast here keeps bad configuration out of the server.
    """
    env = os.environ if environ is None else environ

    raw_level = env.get(f"{ENV_PREFIX}LOG_LEVEL", "INFO").strip().upper()
    if raw_level not in LOG_LEVELS:
        allowed = ", ".join(sorted(LOG_LEVELS))
        raise ValueError(f"{ENV_PREFIX}LOG_LEVEL must be one of: {allowed} (got {raw_level!r})")

    server_name = env.get(f"{ENV_PREFIX}SERVER_NAME", DEFAULT_SERVER_NAME).strip() or DEFAULT_SERVER_NAME

    raw_executable = env.get(f"{ENV_PREFIX}FREECAD_EXECUTABLE")
    freecad_executable = raw_executable.strip() if raw_executable else None

    raw_workspace = env.get(f"{ENV_PREFIX}{WORKSPACE_ENV}")
    workspace = raw_workspace.strip() if raw_workspace else DEFAULT_WORKSPACE

    timeout = DEFAULT_FREECAD_TIMEOUT_SECONDS
    raw_timeout = env.get(f"{ENV_PREFIX}TIMEOUT_SECONDS")
    if raw_timeout and raw_timeout.strip():
        try:
            timeout = float(raw_timeout)
        except ValueError as exc:
            raise ValueError(f"{ENV_PREFIX}TIMEOUT_SECONDS must be a number (got {raw_timeout!r})") from exc
        if timeout <= 0:
            raise ValueError(f"{ENV_PREFIX}TIMEOUT_SECONDS must be positive (got {timeout})")

    queue_timeout_name = f"{ENV_PREFIX}DOCUMENT_QUEUE_TIMEOUT_SECONDS"
    raw_queue_timeout = env.get(queue_timeout_name, "").strip()
    queue_timeout = DEFAULT_DOCUMENT_QUEUE_TIMEOUT_SECONDS
    if raw_queue_timeout:
        try:
            queue_timeout = float(raw_queue_timeout)
        except ValueError as exc:
            raise ValueError(f"{queue_timeout_name} must be a positive finite number") from exc
        if not math.isfinite(queue_timeout) or queue_timeout <= 0:
            raise ValueError(f"{queue_timeout_name} must be a positive finite number")

    raw_taiga_python = env.get(f"{ENV_PREFIX}TAIGA_PYTHON")
    taiga_python = raw_taiga_python.strip() if raw_taiga_python else None

    raw_taiga_model = env.get(f"{ENV_PREFIX}TAIGA_MODEL")
    taiga_model = raw_taiga_model.strip() if raw_taiga_model else None

    taiga_timeout = DEFAULT_TAIGA_TIMEOUT_SECONDS
    raw_taiga_timeout = env.get(f"{ENV_PREFIX}TAIGA_TIMEOUT_SECONDS")
    if raw_taiga_timeout and raw_taiga_timeout.strip():
        try:
            taiga_timeout = float(raw_taiga_timeout)
        except ValueError as exc:
            raise ValueError(
                f"{ENV_PREFIX}TAIGA_TIMEOUT_SECONDS must be a number (got {raw_taiga_timeout!r})"
            ) from exc
        if taiga_timeout <= 0:
            raise ValueError(
                f"{ENV_PREFIX}TAIGA_TIMEOUT_SECONDS must be positive (got {taiga_timeout})"
            )

    raw_taiga_device = env.get(f"{ENV_PREFIX}TAIGA_DEVICE")
    taiga_device = raw_taiga_device.strip() if raw_taiga_device else DEFAULT_TAIGA_DEVICE

    raw_taiga_source = env.get(f"{ENV_PREFIX}TAIGA_SOURCE")
    taiga_source = raw_taiga_source.strip() if raw_taiga_source else DEFAULT_TAIGA_SOURCE
    if not taiga_source:
        taiga_source = None

    taiga_build_timeout = DEFAULT_TAIGA_BUILD_TIMEOUT_SECONDS
    raw_taiga_build_timeout = env.get(f"{ENV_PREFIX}TAIGA_BUILD_TIMEOUT_SECONDS")
    if raw_taiga_build_timeout and raw_taiga_build_timeout.strip():
        try:
            taiga_build_timeout = float(raw_taiga_build_timeout)
        except ValueError as exc:
            raise ValueError(
                f"{ENV_PREFIX}TAIGA_BUILD_TIMEOUT_SECONDS must be a number (got {raw_taiga_build_timeout!r})"
            ) from exc
        if taiga_build_timeout <= 0:
            raise ValueError(
                f"{ENV_PREFIX}TAIGA_BUILD_TIMEOUT_SECONDS must be positive (got {taiga_build_timeout})"
            )

    taiga_episode_timeout = DEFAULT_TAIGA_EPISODE_TIMEOUT_SECONDS
    raw_taiga_episode_timeout = env.get(f"{ENV_PREFIX}TAIGA_EPISODE_TIMEOUT_SECONDS")
    if raw_taiga_episode_timeout and raw_taiga_episode_timeout.strip():
        try:
            taiga_episode_timeout = float(raw_taiga_episode_timeout)
        except ValueError as exc:
            raise ValueError(
                f"{ENV_PREFIX}TAIGA_EPISODE_TIMEOUT_SECONDS must be a number (got {raw_taiga_episode_timeout!r})"
            ) from exc
        if taiga_episode_timeout <= 0:
            raise ValueError(
                f"{ENV_PREFIX}TAIGA_EPISODE_TIMEOUT_SECONDS must be positive (got {taiga_episode_timeout})"
            )

    return Settings(
        server_name=server_name,
        log_level=raw_level,  # type: ignore[arg-type]  # validated against LOG_LEVELS above
        freecad_executable=freecad_executable or None,
        freecad_timeout_seconds=timeout,
        workspace=workspace,
        taiga_python=taiga_python or None,
        taiga_timeout_seconds=taiga_timeout,
        taiga_model=taiga_model or None,
        taiga_device=taiga_device or DEFAULT_TAIGA_DEVICE,
        taiga_build_timeout_seconds=taiga_build_timeout,
        taiga_episode_timeout_seconds=taiga_episode_timeout,
        taiga_source=taiga_source,
        document_queue_timeout_seconds=queue_timeout,
    )
