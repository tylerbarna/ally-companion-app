"""Transport interfaces and shared transfer helpers for On-Handheld and Remote Companion modes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import Any, Protocol

from ..safety import SafetyViolationError, assert_safe_windows_target, strip_win_long_path

DEFAULT_TRANSFER_CHUNK_SIZE = 1048576  # 1 MiB streaming chunk size
NO_HANDHELD_YET = "No handheld is set up yet. Open Setup Wizard to add it."


@dataclass(frozen=True)
class CommandResult:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def notify_transfer_progress(
    progress_cb: Callable[[int, int], Any] | Any | None,
    bytes_done: int,
    bytes_total: int,
) -> None:
    """Dispatch byte progress to a callback ``(done, total)`` or a ``ProgressReporter``."""
    if progress_cb is None:
        return
    if hasattr(progress_cb, "raise_if_cancelled") and callable(progress_cb.raise_if_cancelled):
        progress_cb.raise_if_cancelled()
    if hasattr(progress_cb, "update") and callable(progress_cb.update):
        progress_cb.update(bytes_done=bytes_done, bytes_total=bytes_total)
        return
    if callable(progress_cb):
        progress_cb(bytes_done, bytes_total)


def validate_upload_destination(remote_win_path: str) -> str:
    """Validate an upload destination, enforcing Windows system-folder guards and absolute paths."""
    cleaned = (remote_win_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise SafetyViolationError(f"Invalid upload target path: {remote_win_path!r}")
    return assert_safe_windows_target(cleaned)


def validate_download_paths(remote_win_path: str, local_path: str | Path) -> tuple[str, Path]:
    """Validate read-only remote source and local destination paths against traversal and UNC shares."""
    rem = (remote_win_path or "").strip()
    if not rem or "\x00" in rem:
        raise SafetyViolationError(f"Invalid remote source path: {remote_win_path!r}")
    if strip_win_long_path(rem).startswith(("\\\\", "//")):
        raise SafetyViolationError(f"UNC network paths are blocked in remote path: {remote_win_path}")
    if ".." in PureWindowsPath(rem).parts or ".." in Path(rem).parts:
        raise SafetyViolationError(f"Path traversal ('..') is blocked in remote path: {remote_win_path}")

    loc_str = str(local_path or "").strip()
    if not loc_str or "\x00" in loc_str:
        raise SafetyViolationError(f"Invalid local destination path: {local_path!r}")
    if strip_win_long_path(loc_str).startswith(("\\\\", "//")):
        raise SafetyViolationError(f"UNC network paths are blocked in local path: {local_path}")
    loc_p = Path(loc_str)
    if ".." in PureWindowsPath(loc_str).parts or ".." in loc_p.parts:
        raise SafetyViolationError(f"Path traversal ('..') is blocked in local path: {local_path}")
    return rem, loc_p


class HandheldTransport(Protocol):
    mode_name: str
    target_label: str

    def probe(self) -> dict:
        """Verify basic reachability without modifying anything."""

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        """Run a PowerShell script on the target Windows handheld."""

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        """Run a UTF-8 Python script on the target Windows handheld."""

    def upload_file(
        self,
        local_path: str | Path,
        remote_win_path: str,
        *,
        chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
        progress_cb: Callable[[int, int], Any] | Any | None = None,
    ) -> dict[str, Any]:
        """Stream a local file to a remote .part file, verify SHA-256, and atomically rename."""

    def download_file(
        self,
        remote_win_path: str,
        local_path: str | Path,
        *,
        chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
        progress_cb: Callable[[int, int], Any] | Any | None = None,
    ) -> dict[str, Any]:
        """Stream a remote file to a local .part file, verify SHA-256, and atomically rename."""
