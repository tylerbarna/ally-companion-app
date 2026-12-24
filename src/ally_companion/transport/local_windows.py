"""On-Handheld local Windows execution transport (zero SSH required)."""

from __future__ import annotations

import glob  # noqa: F401 - bundled for embedded run_python payloads in frozen builds
import hashlib
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..safety import (
    SafetyViolationError,
    build_encoded_powershell_argv,
    plain_handheld_text,
    sha256_file,
    strip_powershell_clixml,
    win_long_path,
)
from .base import (
    DEFAULT_TRANSFER_CHUNK_SIZE,
    CommandResult,
    notify_transfer_progress,
    validate_download_paths,
    validate_upload_destination,
)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _staged_copy_with_sha256(
    src_path: Path,
    dst_path: Path,
    *,
    chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
    progress_cb: Callable[[int, int], Any] | Any | None = None,
) -> tuple[int, str]:
    eff_chunk = max(4096, int(chunk_size))
    src_io = Path(win_long_path(str(src_path))) if os.name == "nt" else src_path
    dst_io = Path(win_long_path(str(dst_path))) if os.name == "nt" else dst_path
    if not src_io.is_file():
        raise FileNotFoundError(f"Source file does not exist: {src_path}")

    total_bytes = int(src_io.stat().st_size)
    dst_io.parent.mkdir(parents=True, exist_ok=True)
    if len(dst_path.name) > 210:
        short_tag = hashlib.sha256(dst_path.name.encode("utf-8")).hexdigest()[:16]
        part_leaf = f".ally_cp_{short_tag}.part"
    else:
        part_leaf = f"{dst_path.name}.part"
    part_raw = dst_path.with_name(part_leaf)
    part_io = Path(win_long_path(str(part_raw))) if os.name == "nt" else part_raw

    src_hasher = hashlib.sha256()
    bytes_done = 0
    try:
        with src_io.open("rb") as rfh, part_io.open("wb") as wfh:
            if total_bytes == 0:
                notify_transfer_progress(progress_cb, 0, 0)
            while True:
                buf = rfh.read(eff_chunk)
                if not buf:
                    break
                src_hasher.update(buf)
                wfh.write(buf)
                bytes_done += len(buf)
                notify_transfer_progress(progress_cb, bytes_done, total_bytes)
            wfh.flush()
            os.fsync(wfh.fileno())

        expected_sha = src_hasher.hexdigest()
        actual_size = int(part_io.stat().st_size)
        actual_sha = sha256_file(part_io)
        if actual_size != total_bytes or actual_sha != expected_sha:
            raise SafetyViolationError(
                f"SHA-256 verification failed for {dst_path.name} "
                f"(expected {expected_sha}, got {actual_sha})."
            )
        os.replace(part_io, dst_io)
        return total_bytes, actual_sha
    except BaseException:
        part_io.unlink(missing_ok=True)
        raise


@dataclass
class LocalWindowsTransport:
    mode_name: str = "local_handheld"
    target_label: str = "This Windows Handheld (Local)"

    def probe(self) -> dict:
        return {
            "ok": sys.platform == "win32" or os.name == "nt",
            "mode": self.mode_name,
            "target": self.target_label,
            "message": "Running directly on this Windows device (no SSH setup needed)."
            if os.name == "nt"
            else "Local Windows mode is only available when running directly on a Windows handheld.",
        }

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        if os.name != "nt":
            return CommandResult(1, "", "LocalWindowsTransport requires Windows.")
        try:
            argv = build_encoded_powershell_argv(script, executable="powershell.exe")
            proc = subprocess.run(
                argv,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=timeout,
                check=False,
                creationflags=CREATE_NO_WINDOW,
            )
            return CommandResult(
                proc.returncode,
                strip_powershell_clixml(proc.stdout),
                strip_powershell_clixml(proc.stderr),
            )
        except subprocess.TimeoutExpired:
            return CommandResult(1, "", f"Windows did not finish this within {timeout} seconds. It may still be running.")
        except OSError as exc:
            return CommandResult(1, "", str(exc))

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        if os.name != "nt":
            return CommandResult(1, "", "LocalWindowsTransport requires Windows.")
        is_frozen = bool(getattr(sys, "frozen", False))
        cmd = (
            [sys.executable, "--internal-exec-stdin"]
            if is_frozen
            else [sys.executable, "-X", "utf8", "-u", "-"]
        )
        sub_env = {**os.environ, "PYTHONUTF8": "1"} if is_frozen else None
        try:
            proc = subprocess.run(
                cmd,
                input=script,
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=timeout,
                env=sub_env,
                check=False,
                creationflags=CREATE_NO_WINDOW,
            )
            return CommandResult(proc.returncode, proc.stdout, plain_handheld_text(proc.stderr))
        except subprocess.TimeoutExpired:
            return CommandResult(1, "", f"Windows did not finish this within {timeout} seconds. It may still be running.")
        except OSError as exc:
            return CommandResult(1, "", str(exc))

    def upload_file(
        self,
        local_path: str | Path,
        remote_win_path: str,
        *,
        chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
        progress_cb: Callable[[int, int], Any] | Any | None = None,
    ) -> dict[str, Any]:
        """Stage a local file copy via ``.part`` and verify full SHA-256 before atomic rename."""
        safe_dest = validate_upload_destination(remote_win_path)
        src_p = Path(local_path)
        dst_p = Path(safe_dest)
        written, digest = _staged_copy_with_sha256(
            src_p,
            dst_p,
            chunk_size=chunk_size,
            progress_cb=progress_cb,
        )
        return {
            "ok": True,
            "bytes": written,
            "sha256": digest,
            "local_path": str(src_p),
            "remote_path": str(dst_p),
        }

    def download_file(
        self,
        remote_win_path: str,
        local_path: str | Path,
        *,
        chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
        progress_cb: Callable[[int, int], Any] | Any | None = None,
    ) -> dict[str, Any]:
        """Stage a file read via ``.part`` and verify full SHA-256 before atomic rename."""
        safe_remote, dst_p = validate_download_paths(remote_win_path, local_path)
        src_p = Path(safe_remote)
        written, digest = _staged_copy_with_sha256(
            src_p,
            dst_p,
            chunk_size=chunk_size,
            progress_cb=progress_cb,
        )
        return {
            "ok": True,
            "bytes": written,
            "sha256": digest,
            "local_path": str(dst_p),
            "remote_path": str(src_p),
        }
