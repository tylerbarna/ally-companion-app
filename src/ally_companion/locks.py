"""Cross-process and in-process operation lock manager with automatic crash recovery.

Ownership is an OS file lock on ``operation.lock.held``, so a crash, reboot, reused PID, or changed hostname can
neither leave a permanent lock behind nor let two processes both clear a stale one. ``operation.lock`` only
describes the holder for display.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import threading
import time
from pathlib import Path
from types import TracebackType
from typing import Any, final

from .config import config_dir
from .safety import local_iso_now as _now_local_iso


def _try_os_lock(fd: int) -> bool:
    """Take a non-blocking exclusive OS lock that the kernel drops when this process exits."""
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _release_os_lock(fd: int) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        os.close(fd)


# The first entry that starts an operation's name wins, so exceptions stand before their group.
_PLAIN_NAMES = (
    ("mods.nexus_download", "getting a mod"),
    ("mods.thunderstore_download", "getting a mod"),
    ("mods.", "changing mods"),
    ("saves.restore", "putting back a save"),
    ("saves.find", "finding your saves"),
    ("saves.delete", "deleting a backup"),
    ("saves.", "backing up saves"),
    ("emudeck.backup", "backing up saves"),
    ("sync.", "syncing your saves"),
    ("storage.migrate_sd", "converting the memory card"),
    ("sd_ntfs", "converting the memory card"),
    ("sd.format", "converting the memory card"),
    ("storage.resume_sd", "restoring the memory card"),
    ("sd_restore", "restoring the memory card"),
    ("storage.clean", "clearing leftover files"),
    ("storage.restore_archive", "bringing back a game"),
    ("steam_restore_archive", "bringing back a game"),
    ("storage.archive", "archiving a game"),
    ("steam_archive", "archiving a game"),
    ("storage.move", "moving a game"),
    ("steam_move", "moving a game"),
    ("emulation.", "copying a game"),
    ("media.", "downloading captures"),
    ("transfer", "copying a file"),
    ("bridge.", "copying a file"),
    ("controller.", "saving or restoring controller settings"),
    ("startup.", "changing startup apps"),
    ("presets.", "applying a preset"),
    ("capabilities.", "setting up a feature"),
    ("setup.", "installing the app"),
    ("app.update", "updating Ally Companion"),
    ("computers.", "removing a computer"),
    ("playtime.", "turning play time on or off"),
    ("rescue.", "closing a stuck game"),
    ("power.", "changing the power state"),
    ("agent.", "shutting down"),
)


def plain_operation_name(operation: str) -> str:
    """Say what a task does in a few words, or return an empty string for one this version does not know."""
    return next((words for start, words in _PLAIN_NAMES if operation.startswith(start)), "")


class OperationLockedError(RuntimeError):
    """Raised when another mutating operation already holds the companion lock."""

    def __init__(
        self,
        message: str = "",
        *,
        holder: str = "",
        operation: str = "",
        job_id: str = "",
        started_at: str = "",
        clears_in: float = 0,
    ) -> None:
        """``clears_in`` is given in seconds when whoever started the task has stopped reporting."""
        self.holder = holder
        self.operation = operation
        self.job_id = job_id
        self.started_at = started_at
        if not message:
            doing = plain_operation_name(operation)
            # A phone's holder is "mobile:<its name>", and one read from the handheld ends in "on <computer>".
            where = holder[7:] if holder.startswith("mobile:") else holder.partition(" on ")[2]
            message = (
                f"Another task is still running{f': {doing}' if doing else ''}"
                f"{f' (started on {where})' if where else ''}. Wait for it to finish, then try again."
            )
            if clears_in > 0:
                minutes = max(1, round(clears_in / 60))
                message += (
                    " It has not reported for a while. If it was cut off, for example by a lost connection, "
                    f"the handheld is free again in about {minutes} minute{'' if minutes == 1 else 's'}."
                )
        super().__init__(message)

    def to_dict(self) -> dict[str, str]:
        return {
            "holder": self.holder,
            "operation": self.operation,
            "job_id": self.job_id,
            "started_at": self.started_at,
            "message": str(self),
        }


@final
class LockLease:
    """Context-managed handle representing an acquired OperationLockManager lease."""

    def __init__(self, manager: OperationLockManager, metadata: dict[str, Any], path: Path) -> None:
        self._manager = manager
        self.metadata = dict(metadata)
        self.path = path
        self._released = False

    def __enter__(self) -> LockLease:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()

    def release(self) -> None:
        if not self._released:
            self._released = True
            self._manager.release(self)


class OperationLockManager:
    """Coordinates exclusive mutating tasks across threads and local companion processes."""

    def __init__(
        self,
        lock_path: Path | None = None,
        *,
        read_retries: int = 3,
        retry_delay_seconds: float = 0.01,
    ) -> None:
        """Create a lock manager backed by an RLock and config_dir()/operation.lock.

        Args:
            lock_path: Optional explicit lock file path; defaults to ``config_dir() / "operation.lock"``.
            read_retries: Retry count when reading a newly created lock file during contention.
            retry_delay_seconds: Delay in seconds between contention metadata read retries.
        """
        self._explicit_lock_path = lock_path
        self._read_retries = max(1, int(read_retries))
        self._retry_delay_seconds = max(0.0, float(retry_delay_seconds))
        self._lock = threading.RLock()
        self._active_lease: LockLease | None = None
        self._held_fd: int | None = None

    @property
    def lock_path(self) -> Path:
        if self._explicit_lock_path is not None:
            return self._explicit_lock_path
        return config_dir() / "operation.lock"

    def _read_lock_file(self, path: Path) -> dict[str, Any]:
        """Return the holder description, or an empty dict while it is missing or still being written."""
        for attempt in range(self._read_retries):
            try:
                parsed = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    return parsed
            except (OSError, ValueError):
                pass
            if attempt + 1 < self._read_retries:
                time.sleep(self._retry_delay_seconds)
        return {}

    def _open_held_file(self) -> int:
        path = self.lock_path
        path.parent.mkdir(parents=True, exist_ok=True)
        # Never unlinked: removing a file others may have open would let two processes lock different inodes.
        return os.open(str(path.with_name(path.name + ".held")), os.O_CREAT | os.O_RDWR, 0o600)

    @staticmethod
    def _locked_error(meta: dict[str, Any]) -> OperationLockedError:
        return OperationLockedError(
            holder=str(meta.get("holder") or "another session"),
            operation=str(meta.get("operation") or "operation"),
            job_id=str(meta.get("job_id") or ""),
            started_at=str(meta.get("started_at") or ""),
        )

    def acquire(
        self,
        operation: str,
        *,
        holder: str = "desktop_web",
        job_id: str = "",
    ) -> LockLease:
        """Acquire the cross-process operation lock or raise OperationLockedError immediately."""
        with self._lock:
            if self._active_lease is not None:
                raise self._locked_error(self._active_lease.metadata)

            path = self.lock_path
            fd = self._open_held_file()
            # current_lock() in another process holds the OS lock for an instant, so allow a few attempts.
            owned = False
            for attempt in range(self._read_retries):
                if _try_os_lock(fd):
                    owned = True
                    break
                if attempt + 1 < self._read_retries:
                    time.sleep(self._retry_delay_seconds)
            if not owned:
                os.close(fd)
                raise self._locked_error(self._read_lock_file(path))

            try:
                meta = {
                    "holder": (holder or "desktop_web").strip() or "desktop_web",
                    "operation": (operation or "operation").strip() or "operation",
                    "job_id": (job_id or "").strip(),
                    "started_at": _now_local_iso(),
                    "pid": os.getpid(),
                    "hostname": socket.gethostname(),
                    "token": secrets.token_hex(8),
                }
                tmp = path.with_name(f"{path.name}.{meta['token']}.tmp")
                tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
                os.replace(tmp, path)
            except BaseException:
                _release_os_lock(fd)
                raise

            self._held_fd = fd
            self._active_lease = LockLease(self, meta, path)
            return self._active_lease

    def release(self, lease: LockLease | None = None) -> None:
        """Release an active lock lease and remove its description file."""
        with self._lock:
            target = lease or self._active_lease
            if target is None or target is not self._active_lease or self._held_fd is None:
                return
            fd, self._held_fd = self._held_fd, None
            self._active_lease = None
            try:
                target.path.unlink(missing_ok=True)
            except OSError:
                pass  # Display-only file; the OS lock released below is what other processes check.
            finally:
                _release_os_lock(fd)

    def current_lock(self) -> dict[str, Any] | None:
        """Return holder metadata while a live process owns the lock, else None."""
        with self._lock:
            if self._active_lease is not None:
                return dict(self._active_lease.metadata)
            path = self.lock_path
            if not path.parent.is_dir():
                return None
            fd = self._open_held_file()
            if _try_os_lock(fd):
                _release_os_lock(fd)
                return None
            os.close(fd)
            meta = self._read_lock_file(path)
            return meta or {"holder": "another session", "operation": "operation", "job_id": "", "started_at": ""}

    def is_locked(self) -> bool:
        """Return True when a live operation currently holds the lock."""
        return self.current_lock() is not None
