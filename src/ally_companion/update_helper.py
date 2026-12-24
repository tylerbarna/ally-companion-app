"""Put a downloaded update in place after the app has closed, and go back if the new version does not start.

A program cannot replace the files it is running from, so a copy of the version in use does it. That copy stays beside
the app until the new version has shown its page. These small files in the work folder are how the two versions talk,
so later versions must keep their names and meaning:

- ``plan.json``: what the helper is doing. ``state`` goes from ready to replacing, starting and done.
- ``started.json``: written by the new version as soon as it runs, with its process number.
- ``confirmed.json``: written by the new version when its page has loaded. Only then is the old version removed.

What a person added inside the app's folders is kept, except in the app's own code (``src/ally_companion``, ``_internal``).
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import __version__
from .config import config_dir, config_path
from .locks import (
    LockLease,
    OperationLockedError,
    OperationLockManager,
    _release_os_lock,
    _try_os_lock,
)
from .safety import sha256_file, write_bytes_atomic, write_json_atomic
from .updates import (
    INSTALLER_ASSET,
    UNINSTALL_KEY,
    WORK_DIR_NAME,
    Install,
    UpdateError,
    find_install,
    is_newer,
    keep_settings_copy,
    read_json,
    remember_left_version,
    save_result,
    version_in,
)

HELPER_ARGUMENT = "--internal-finish-update"
CLOSE_SECONDS = 120.0
START_SECONDS = 180.0
INSTALLER_SECONDS = 900.0
FIRST_SIGN_SECONDS = 45.0  # after the command that opens the app has ended without the app showing up
STUCK_SECONDS = 75.0  # while the app is open but has not run any of its own code, as behind Windows' error message
_RETRY_SECONDS = 20.0
_PLAN_LIFETIME = 3600.0
_RUN_ONCE_KEY = r"Software\Microsoft\Windows\CurrentVersion\RunOnce"
_RUN_ONCE_NAME = "AllyCompanionUpdate"
_PHONE_TASK = "AllyCompanion-Mobile-Agent"  # from setup/Setup-Handheld-Mobile.ps1
_FROZEN_PARTS = ("AllyCompanion.exe", "_internal")
_OPEN_TWICE = "Ally Companion is open in another window too. Close that window, then update again."


# --- Processes ---------------------------------------------------------------------------------------------------


def is_running(pid: int) -> bool:
    """Return True while a process with this number exists."""
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE; os.kill would end the process here
        if not handle:
            return bool(ctypes.get_last_error() == 5)  # it exists, but belongs to someone else
        try:
            return bool(kernel32.WaitForSingleObject(handle, 0) == 0x102)  # WAIT_TIMEOUT
        finally:
            kernel32.CloseHandle(handle)
    with contextlib.suppress(OSError):
        os.waitpid(pid, os.WNOHANG)  # a program this one started stays listed after it ends, until it is asked for
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _end(pid: int) -> None:
    """Close a new version that never showed its page."""
    if not is_running(pid):
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False, timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    else:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
        if not _wait(lambda: not is_running(pid), 5):
            with contextlib.suppress(OSError):
                os.kill(pid, signal.SIGKILL)
    _wait(lambda: not is_running(pid), 10)


def _wait(done: Callable[[], bool], seconds: float) -> bool:
    end = time.monotonic() + seconds
    while not done():
        if time.monotonic() >= end:
            return False
        time.sleep(0.2)
    return True


def _clean_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"  # else a packaged copy would use the files of the one that starts it
    return env


def _spawn(command: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.Popen[bytes]:
    """Start a program that outlives this one."""
    options: dict[str, Any] = {
        "cwd": str(cwd), "env": env, "close_fds": True,
        "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
    }
    if os.name != "nt":
        return subprocess.Popen(command, start_new_session=True, **options)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
    try:
        return subprocess.Popen(command, creationflags=flags | 0x01000000, **options)  # CREATE_BREAKAWAY_FROM_JOB
    except OSError:
        return subprocess.Popen(command, creationflags=flags, **options)


def _python() -> str:
    python = Path(sys.executable)
    windowless = python.with_name("pythonw.exe")
    return str(windowless if python.name.lower() == "python.exe" and windowless.is_file() else python)


# --- The app's side ----------------------------------------------------------------------------------------------


def work_is_in_use(work: Path) -> bool:
    """Return True while a helper is busy in this work folder."""
    plan = read_json(work / "plan.json")
    at = plan.get("at")
    if not isinstance(at, (int, float)) or not 0 <= time.time() - at < _PLAN_LIFETIME:
        return False
    return is_running(int(plan.get("helper_pid") or 0))


def has_old_files(work: Path) -> bool:
    """Return True while the work folder holds files that may still have to go back into the app's folder."""
    return bool(_parts(work / "previous"))


def room_for_replacing(install: Install) -> int:
    """Return how much space a packaged app needs besides the download: for the helper's copy and the new files."""
    if not install.kind.startswith("windows_"):
        return 0
    return 2 * sum(p.stat().st_size for part in _FROZEN_PARTS for p in [install.root / part, *(install.root / part).rglob("*")] if p.is_file())


def _helper_command(work: Path) -> list[str]:
    """Return the command that runs the helper's own copy, also from Windows' sign-in list without our settings.

    Windows ignores entries of more than 260 characters there, so it names no other file. See ``own_plan``.
    """
    helper = work / "helper"
    if getattr(sys, "frozen", False):
        return [str(helper / _FROZEN_PARTS[0]), HELPER_ARGUMENT]
    return [_python(), str(helper / "ally_companion" / "__main__.py"), HELPER_ARGUMENT]


def start_helper(
    install: Install, version: str, *, quiet: bool = False, start: Callable[..., int] | None = None
) -> int:
    """Start the copy that will replace the files once this process has ended. Returns its process number.

    ``quiet`` is for an update that a computer asked for: no window opens, and running the new version once is the test.
    """
    work = install.work_dir
    helper = work / "helper"
    skip = shutil.ignore_patterns("__pycache__")
    if getattr(sys, "frozen", False):
        helper.mkdir()
        shutil.copy2(install.root / _FROZEN_PARTS[0], helper / _FROZEN_PARTS[0])
        shutil.copytree(install.root / _FROZEN_PARTS[1], helper / _FROZEN_PARTS[1])
    else:
        shutil.copytree(Path(__file__).resolve().parent, helper / "ally_companion", ignore=skip)
    plan_path = work / "plan.json"
    plan = {
        "kind": install.kind, "root": str(install.root), "old": __version__, "new": version,
        "app_pid": os.getpid(), "helper_pid": os.getpid(), "state": "ready", "at": time.time(), "quiet": quiet,
    }
    write_json_atomic(plan_path, plan)
    if start is not None:
        return start(_helper_command(work), helper)
    return _spawn(_helper_command(work), cwd=helper, env=_clean_env()).pid


def _start_beside(command: list[str], folder: Path) -> int:
    """Have Windows itself start a program. What this one starts would end together with the connection of the computer."""
    line, place = (text.replace("'", "''") for text in (subprocess.list2cmdline(command), str(folder)))
    script = (
        "$p = Invoke-CimMethod -ClassName Win32_Process -MethodName Create"
        f" -Arguments @{{ CommandLine = '{line}'; CurrentDirectory = '{place}' }};"
        " if ($p.ReturnValue -ne 0) { exit 1 }; $p.ProcessId"
    )
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True, text=True, check=False, timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={name: value for name, value in os.environ.items() if name.upper() != "PSMODULEPATH"},
    )
    number = done.stdout.strip()
    if done.returncode != 0 or not number.isdigit():
        raise UpdateError("Windows on the handheld did not start the update. Nothing was changed there.")
    return int(number)


def take_installer(installer: Path, sha256: str, version: str) -> None:
    """On the handheld: begin the update that a computer sent. It goes on after this has ended.

    The computer has checked where the file comes from. This makes sure that the same file arrived.
    """
    install = find_install()
    if install.kind != "windows_installer" or install.problem:
        raise UpdateError(install.problem or "The app on the handheld was not installed with its installer.")
    work = install.work_dir
    if not _wait(lambda: not work_is_in_use(work), 10) or has_old_files(work):
        raise UpdateError("Another update is still being finished on the handheld. Open Ally Companion there once, then try again.")
    # A computer may just be reading something with this app, so look more than once.
    if not _wait(lambda: not other_windows() and not _programs_in(install.root), 10):
        raise UpdateError("Ally Companion is open on the handheld. Close it there, then try again. The version there still works.")
    ready = False
    try:
        def cleared() -> bool:
            shutil.rmtree(work, ignore_errors=True)  # Windows may hold on to the last helper for a moment
            return not work.exists()

        _wait(cleared, 20)
        (work / "new").mkdir(parents=True)
        target = work / "new" / INSTALLER_ASSET
        shutil.copy2(installer, target)
        if sha256_file(target) != sha256:
            raise UpdateError("The app did not reach the handheld complete. Try again.")
        start_helper(install, version, quiet=True, start=_start_beside)
        ready = True
    except OSError as exc:
        raise UpdateError(f"The update could not be prepared on the handheld: {exc.strerror or exc}. Nothing was changed there.") from exc
    finally:
        if not ready:
            shutil.rmtree(work, ignore_errors=True)


def note_starting() -> None:
    """Tell a waiting helper that this new version runs, and clear up after an update that is over."""
    install = find_install()
    work = install.work_dir
    if not work.is_dir():
        # The app was closed while it removed the old version, so go on with that.
        threading.Thread(target=_remove_old_versions, args=(work,), name="ally-update-clear-up", daemon=True).start()
        return
    plan = read_json(work / "plan.json")
    if plan.get("state") in ("replacing", "starting") and plan.get("new") == __version__:
        # The old version is the only way back until this one has shown its page.
        if plan["state"] == "starting":
            with contextlib.suppress(OSError):
                write_json_atomic(work / "started.json", {"pid": os.getpid(), "version": __version__})
        return
    threading.Thread(target=_clear_up, args=(install,), name="ally-update-clear-up", daemon=True).start()


def confirm_started() -> None:
    """The page has loaded, so this version works and the old one is no longer needed."""
    install = find_install()
    work = install.work_dir
    plan = read_json(work / "plan.json")
    if plan.get("state") not in ("replacing", "starting") or plan.get("new") != __version__:
        return
    if plan["state"] == "starting":
        with contextlib.suppress(OSError):
            write_json_atomic(work / "confirmed.json", {"pid": os.getpid(), "version": __version__})
    # The helper does this too. But after an update that an older version made, its helper does not know about it.
    remember_left_version(str(plan.get("old") or ""), __version__)
    threading.Thread(target=_clear_up, args=(install,), name="ally-update-clear-up", daemon=True).start()


def _clear_up(install: Install) -> None:
    """Remove the work folder once no helper needs it. Finish a replacement that was cut off, for example by a power cut."""
    work = install.work_dir
    mine = read_json(work / "plan.json").get("at")
    if not _wait(lambda: not work_is_in_use(work), START_SECONDS + 60):
        return
    plan = read_json(work / "plan.json")
    if plan.get("at") != mine:
        return  # Someone pressed Update again in the meantime, and this is the new download.
    if plan.get("state") in ("replacing", "starting") and not _finish_cut_off(install, plan):
        return
    if plan.get("new") == __version__ and install.kind in ("folder", "handheld"):
        try:
            for part in _parts(work / "previous"):
                if part.parts[0] != "src":
                    _put_missing_back(work / "previous" / part, install.root / part)
        except OSError:
            return  # The old files stay, and the next start tries again.
    _set_run_once(None)
    # Moved away in one step, so a new download can never lose files to a removal that is still going on.
    old = work.with_name(f"{work.name}-old-{os.getpid()}")
    with contextlib.suppress(OSError):
        _move(work, old)  # Windows may hold the helper's program for a moment after it has ended
    _remove_old_versions(work)


def _remove_old_versions(work: Path) -> None:
    """Nothing in these folders is needed any more. The Windows installer's script removes them by the same name."""
    for left in work.parent.glob(f"{work.name}-old-*"):
        shutil.rmtree(left, ignore_errors=True)


def _put_missing_back(old: Path, now: Path) -> None:
    """Folders are replaced as a whole, so bring back what a person had added inside one."""
    if old.name == "__pycache__":
        return
    if not os.path.lexists(now):
        old.rename(now)
    elif old.is_dir() and now.is_dir() and not old.is_symlink() and not now.is_symlink():
        for entry in list(old.iterdir()):
            _put_missing_back(entry, now / entry.name)


def _finish_cut_off(install: Install, plan: dict[str, Any]) -> bool:
    """Bring files that were left halfway in line with the version that is running now."""
    work, root = install.work_dir, install.root
    if __version__ not in (plan.get("new"), plan.get("old")):
        return True  # Someone installed another version by hand since then. Its files are the right ones.
    if plan.get("opened") and plan.get("old") == __version__:
        try:
            _settings_back(work)
        except OSError:
            return False
    if install.kind in ("mac_app", "windows_installer"):
        return True  # One step, or an installer that can be run again: this app would not run if it were halfway.
    use, aside = ("new", "previous") if plan.get("new") == __version__ else ("previous", "new")
    with contextlib.suppress(OSError):
        for part in _parts(work / use):
            place, away = root / part, work / aside / part
            if place.exists():
                away.parent.mkdir(parents=True, exist_ok=True)
                _move(place, away, 0)
            _move(work / use / part, place, 0)
        return True
    return False


def _parts(folder: Path) -> list[Path]:
    """Return what is replaced as a whole, relative to the app's folder.

    The phone server of a handheld works in the ``src`` folder, and Windows does not rename a folder a program works
    in. So ``src`` itself stays, and what is in it is replaced.
    """
    if not folder.is_dir():
        return []
    names = sorted(p.name for p in folder.iterdir())
    inside = sorted(Path("src") / p.name for p in (folder / "src").iterdir()) if "src" in names else []
    return [*(Path(n) for n in names if n != "src"), *inside]


def _programs_in(folder: Path) -> list[int]:
    """Return the other programs on this Windows computer that were started from a file in this folder."""
    if sys.platform != "win32":
        return []
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, ctypes.c_uint32, ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_uint32)
    ]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    pids, used = (ctypes.c_uint32 * 8192)(), ctypes.c_uint32()
    if not kernel32.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(used)):
        return []
    start = os.path.normcase(str(folder)) + os.sep
    found = []
    for pid in pids[: used.value // 4]:
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        name, size = ctypes.create_unicode_buffer(1024), ctypes.c_uint32(1024)
        if kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
            path = os.path.normcase(name.value)
            if pid != os.getpid() and path.startswith(start) and WORK_DIR_NAME not in path:
                found.append(int(pid))
        kernel32.CloseHandle(handle)
    return found


_my_windows: dict[str, int] = {}  # the files this process holds, for as long as it runs


def note_open_window() -> None:
    """Hold a file for as long as this window is open. The system lets go of it when the program ends, however it ends."""
    folder = config_dir() / "open-windows"
    with contextlib.suppress(OSError):
        other_windows()  # clears away what earlier windows left
        folder.mkdir(parents=True, exist_ok=True)
        for _ in range(5):
            path = folder / f"{os.getpid()}-{secrets.token_hex(4)}"
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            if _try_os_lock(fd):
                _my_windows[str(path)] = fd
                return
            os.close(fd)  # another window was just looking at it


def other_windows() -> bool:
    """Return True while another window uses the same settings. It would save old settings over newer ones."""
    folder, found = config_dir() / "open-windows", False
    for path in folder.iterdir() if folder.is_dir() else ():
        if str(path) in _my_windows:
            continue
        with contextlib.suppress(OSError):
            fd = os.open(path, os.O_RDWR)
            if not _try_os_lock(fd):
                os.close(fd)
                found = True
                continue
            _release_os_lock(fd)
            path.unlink(missing_ok=True)
    return found


def refuse_when_open_twice(install: Install) -> None:
    """A second window would go on with half old, half new files, and Windows would not let go of a packaged app's files."""
    # A short task of this window may still be ending, so look more than once.
    packaged = install.kind.startswith("windows_")
    if not _wait(lambda: not other_windows() and not (packaged and _programs_in(install.root)), 5):
        raise UpdateError(f"{_OPEN_TWICE} Nothing was changed, and this version still works.")


def _set_run_once(command: list[str] | None) -> None:
    """Have Windows finish or undo the replacement at the next sign-in, in case the power goes out during it."""
    if sys.platform != "win32":
        return
    import winreg

    with contextlib.suppress(OSError), winreg.CreateKey(winreg.HKEY_CURRENT_USER, _RUN_ONCE_KEY) as key:
        if command is None:
            winreg.DeleteValue(key, _RUN_ONCE_NAME)
        else:
            winreg.SetValueEx(key, _RUN_ONCE_NAME, 0, winreg.REG_SZ, subprocess.list2cmdline(command))


def _restart_phone_server() -> None:
    """The phone server on a handheld would go on with the old version's code. Only one that is running is started again."""
    if sys.platform != "win32":
        return
    script = (
        f"$t = Get-ScheduledTask -TaskName '{_PHONE_TASK}' -ErrorAction SilentlyContinue;"
        "if ($t -and $t.State -eq 'Running') { $t | Stop-ScheduledTask; Start-Sleep 2; $t | Start-ScheduledTask }"
    )
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, check=False,
            timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


# --- The helper's side -------------------------------------------------------------------------------------------


def _move(source: Path, target: Path, seconds: float = _RETRY_SECONDS) -> None:
    """Rename, waiting a little while Windows or a virus scanner still holds the file."""
    end = time.monotonic() + seconds
    while True:
        try:
            if target.exists():
                raise FileExistsError(17, "already there", str(target))
            source.rename(target)
            return
        except FileExistsError:
            raise
        except OSError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.5)


def _swap(one: Path, other: Path) -> bool:
    """Exchange two folders in a single step, as macOS can on its own drives, so that neither is ever missing."""
    if sys.platform != "darwin":
        return False
    import ctypes

    try:
        exchange = ctypes.CDLL(None, use_errno=True).renamex_np
    except (AttributeError, OSError):
        return False
    return bool(exchange(os.fsencode(one), os.fsencode(other), ctypes.c_uint(2)) == 0)  # RENAME_SWAP


def _write_out(folder: Path) -> None:
    """Have the drive store these files now, so that a power cut after the old version is gone cannot leave them empty."""
    windows = os.name == "nt"
    for path in (folder, *folder.rglob("*")):
        if path.is_symlink() or (windows and path.is_dir()):
            continue
        with contextlib.suppress(OSError):  # some drives in a network cannot do this
            file = os.open(path, os.O_RDWR if windows else os.O_RDONLY)
            try:
                os.fsync(file)
            finally:
                os.close(file)


def _version_of(kind: str, root: Path) -> str:
    """Return the version of the app in this folder, or nothing when there is none."""
    inside = "Contents/Resources/app" if kind == "mac_app" else "_internal" if kind.startswith("windows_") else ""
    return version_in(root / inside / "src" / "ally_companion")


class _Replacement:
    """The renames made so far, so that every one of them can be taken back."""

    def __init__(self, plan: dict[str, Any], work: Path) -> None:
        self.kind = str(plan["kind"])
        self.root = Path(str(plan["root"]))
        self.old = str(plan["old"])
        self.work = work
        self.moves: list[tuple[Path, Path]] = []
        self.swapped: tuple[Path, Path] | None = None
        (work / "previous").mkdir(exist_ok=True)

    def _pairs(self) -> Iterator[tuple[Path | None, Path, Path]]:
        """Yield where each new part is, where it belongs, and where the old one waits."""
        previous = self.work / "previous"
        if self.kind == "mac_app":
            yield self.work / "new" / "Ally Companion.app", self.root, previous / self.root.name
        elif self.kind == "windows_installer":
            for name in _FROZEN_PARTS:
                yield None, self.root / name, previous / name
        else:
            for part in _parts(self.work / "new"):
                yield self.work / "new" / part, self.root / part, previous / part

    def _do(self, source: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        _move(source, target)
        self.moves.append((source, target))

    def put_new_in(self) -> None:
        if self.kind == "windows_installer":
            for record in self.root.glob("unins000.*"):
                shutil.copy2(record, self.work / record.name)
        pairs = list(self._pairs())
        for new, place, aside in pairs:
            if self.kind == "mac_app" and new is not None and place.exists() and _swap(new, place):
                self.swapped = (new, place)
                continue
            if place.exists():
                self._do(place, aside)
            if new is not None:
                self._do(new, place)
        if self.kind == "windows_installer":
            setup = subprocess.Popen(
                [
                    str(self.work / "new" / INSTALLER_ASSET), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
                    "/CURRENTUSER", f"/DIR={self.root}",
                ],
                env=_clean_env(),
            )
            if not _wait(lambda: setup.poll() is not None, INSTALLER_SECONDS):
                _end(setup.pid)  # with the second program it starts, which would go on writing files
                raise OSError("the installer took too long")
            if setup.returncode != 0 or not (self.root / _FROZEN_PARTS[0]).is_file():
                raise OSError(f"the installer stopped (code {setup.returncode})")
        for _new, place, _aside in pairs:
            _write_out(place)

    def put_old_back(self) -> None:
        if self.kind == "windows_installer":
            failed = self.work / "failed"
            failed.mkdir(exist_ok=True)
            for _new, place, aside in self._pairs():
                if (place, aside) in self.moves and place.exists():  # what stands there now is the installer's
                    _move(place, failed / place.name)
        if self.swapped:
            if not _swap(*self.swapped):
                raise OSError("macOS did not exchange the two versions")
            self.swapped = None
        while self.moves:
            source, target = self.moves[-1]
            _move(target, source)
            self.moves.pop()
        if self.kind == "windows_installer":
            for record in self.work.glob("unins000.*"):
                shutil.copy2(record, self.root / record.name)
            _set_listed_version(self.old)


def _set_listed_version(version: str) -> None:
    """Show the right version in Windows' list of installed apps after going back."""
    if sys.platform != "win32":
        return
    import winreg

    with contextlib.suppress(OSError), winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "DisplayVersion", 0, winreg.REG_SZ, version)
        winreg.SetValueEx(key, "DisplayName", 0, winreg.REG_SZ, f"Ally Companion version {version}")


def open_app(kind: str, root: Path) -> subprocess.Popen[bytes]:
    """Open the installed app in its own window."""
    env = _clean_env()
    if kind == "mac_app":
        keep = [f"{k}={v}" for k, v in env.items() if k.startswith("ALLY_COMPANION_")]
        extra = [part for pair in keep for part in ("--env", pair)]
        return _spawn(["/usr/bin/open", "-n", *extra, str(root)], cwd=root.parent, env=env)
    if kind.startswith("windows_"):
        return _spawn([str(root / _FROZEN_PARTS[0]), "web", "--app"], cwd=root, env=env)
    env["PYTHONPATH"] = str(root / "src")
    return _spawn([_python(), "-m", "ally_companion", "web", "--app"], cwd=root, env=env)


def _starts_well(work: Path, version: str, opened: subprocess.Popen[bytes], seconds: float) -> bool:
    """Wait until the new version has shown its page. Stop early when it has clearly ended."""
    end = time.monotonic() + seconds
    ended_at = 0.0
    while time.monotonic() < end:
        if read_json(work / "confirmed.json").get("version") == version:
            return True
        pid = int(read_json(work / "started.json").get("pid") or 0)
        code = opened.poll()
        # On a Mac this is the short "open" command, whose success says nothing about the app.
        silent = code in (None, 0) and end - time.monotonic() < seconds - (STUCK_SECONDS if code is None else FIRST_SIGN_SECONDS)
        gone = not is_running(pid) if pid else code not in (None, 0) or silent
        if gone:
            ended_at = ended_at or time.monotonic()
            if time.monotonic() - ended_at > 3:
                return False
        time.sleep(0.25)
    return False


def _opens_well(
    work: Path, plan: dict[str, Any], open_it: Callable[[str, Path], subprocess.Popen[bytes]], seconds: float
) -> bool:
    """Open the new version and wait for its page. Close it again when the page does not come."""
    try:
        (work / "started.json").unlink(missing_ok=True)  # one from before a restart names another program
        opened = open_it(str(plan["kind"]), Path(str(plan["root"])))
    except OSError:
        return False
    if _starts_well(work, str(plan["new"]), opened, seconds):
        return True
    for pid in (int(read_json(work / "started.json").get("pid") or 0), opened.pid if opened.poll() is None else 0):
        _end(pid)
    return False


def _hold_other_tasks(seconds: float) -> LockLease | None:
    """Keep other tasks, such as one started from the phone, from running while files are replaced."""
    manager = OperationLockManager()
    end = time.monotonic() + seconds
    while True:
        try:
            return manager.acquire("app.update", holder="update_helper")
        except OperationLockedError:
            if time.monotonic() >= end:
                return None
            time.sleep(0.5)


def _settings_back(work: Path) -> None:
    """Undo what a version that did not work changed in the settings. A failure leaves the whole file as it was."""
    kept, settings = work / "settings-before.json", config_path()
    before = kept.read_bytes() if kept.is_file() else b""
    now = settings.read_bytes() if settings.is_file() else b""
    try:
        usable = isinstance(json.loads(before), dict)
    except ValueError:
        usable = False  # damaged, for example by a power cut, so what is there now is better
    if not usable or now == before:
        return
    if now:
        with contextlib.suppress(OSError):
            write_bytes_atomic(settings.with_name(f"{settings.name}.before-going-back"), now)
    write_bytes_atomic(settings, before)


def _answers(root: Path, version: str) -> bool:
    """Return True when the app in this folder runs and says that it is this version."""
    question = "import ally_companion, ally_companion.web.server; print(ally_companion.__version__)"
    try:
        done = subprocess.run(
            [str(root / _FROZEN_PARTS[0]), "-I", "-c", question], capture_output=True, text=True, check=False, timeout=90,
            env=_clean_env(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 0 and done.stdout.strip() == version


class _Helper:
    """One run of the helper, with what it writes down for the app and for a next run."""

    def __init__(self, plan_path: Path, open_it: Callable[[str, Path], subprocess.Popen[bytes]]) -> None:
        self.plan_path, self.work, self.open_it = plan_path, plan_path.parent, open_it
        self.plan = read_json(plan_path)
        self.old, self.new, self.kind = (str(self.plan[k]) for k in ("old", "new", "kind"))
        self.root = Path(str(self.plan["root"]))
        self.quiet = self.plan.get("quiet") is True

    def works(self, seconds: float) -> bool:
        if self.quiet:
            return _answers(self.root, self.new)
        return _opens_well(self.work, self.plan, self.open_it, seconds)

    def note(self, state: str) -> None:
        self.plan.update(state=state, helper_pid=os.getpid())
        write_json_atomic(self.plan_path, self.plan)

    def take_over(self) -> None:
        """Go on with what an earlier run began. Windows takes its entry off the list before it runs it, so put it back
        first. The number of that run's process means nothing any more, and may even be another program's by now."""
        _set_run_once(_helper_command(self.work))
        self.plan["at"] = time.time()
        with contextlib.suppress(OSError):
            if self.plan["state"] == "starting":
                self.note_opening()
            else:
                self.note("replacing")

    def note_opening(self) -> None:
        self.plan["opened"] = True
        write_json_atomic(self.work / "going-back.json", {**self.plan, "state": "replacing", "helper_pid": os.getpid()})
        self.note("starting")

    def note_going_back(self) -> None:
        """Going back must work on a full drive too, so this puts a file in place that was written earlier."""
        self.plan["state"] = "replacing"
        with contextlib.suppress(OSError):
            os.replace(self.work / "going-back.json", self.plan_path)
            return
        with contextlib.suppress(OSError):
            self.note("replacing")

    def finish(self, *, ok: bool, message: str, over: bool = True, reopen: bool = True) -> int:
        """Say how it went. ``over`` is False while something is left for the next start or sign-in to repair."""
        with contextlib.suppress(OSError):
            save_result(ok=ok, old=self.old, new=self.new, message=message)
        if over:
            with contextlib.suppress(OSError):
                self.note("done")
            _set_run_once(None)
        if reopen and not self.quiet:
            with contextlib.suppress(OSError):
                self.open_it(self.kind, self.root)
        return 0 if ok else 1

    def went_well(self) -> int:
        did = "went back" if is_newer(self.old, self.new) else "was updated"
        # Only now, because settings that are put back after a failure must not lose or keep this by mistake.
        remember_left_version(self.old, self.new)
        code = self.finish(ok=True, message=f"Ally Companion {did} from {self.old} to {self.new}.", reopen=False)
        if self.quiet:  # else the app does this when it opens, which may be long after the next update
            shutil.rmtree(self.work / "previous", ignore_errors=True)
        if self.kind == "handheld":
            _restart_phone_server()
        return code

    def go_back(self, problem: str, put_back: Callable[[], None]) -> int:
        """Bring the old version back. Renames come first, because they need no free space."""
        self.note_going_back()
        try:
            put_back()
        except OSError as exc:
            return self.finish(ok=False, over=False, message=(
                f"{problem}, and version {self.old} could not be put back completely ({exc.strerror or exc})."
                " Download Ally Companion again."
            ))
        try:
            if self.plan.get("opened"):
                _settings_back(self.work)
        except OSError as exc:
            return self.finish(ok=False, over=False, message=(
                f"{problem}, so version {self.old} was put back. Your earlier settings could not be put back yet"
                f" ({exc.strerror or exc}). Free up space on this computer, then close and open Ally Companion."
            ))
        return self.finish(
            ok=False, message=f"{problem}, so version {self.old} was put back. Your settings are as they were before the update."
        )

    def put_back_from_folder(self) -> None:
        """Put back what lies in the work folder. An earlier run made the renames, so there is no list of them."""
        work, root = self.work, self.root
        if self.kind == "mac_app":
            self._put_mac_app_back()
            return
        installed = self.kind == "windows_installer"
        for part in [Path(n) for n in _FROZEN_PARTS] if installed else _parts(work / "previous"):
            before, place = work / "previous" / part, root / part
            if not before.exists():
                continue
            if place.exists():
                (work / "failed" / part).parent.mkdir(parents=True, exist_ok=True)
                _move(place, work / "failed" / part)
            _move(before, place)
        for record in work.glob("unins000.*"):
            shutil.copy2(record, root / record.name)
        if installed:
            _set_listed_version(self.old)

    def _put_mac_app_back(self) -> None:
        """The old app waits where the new one was, because macOS exchanges the two, or else in ``previous``."""
        if _version_of(self.kind, self.root) == self.old:
            return
        for before in (self.work / "new" / "Ally Companion.app", self.work / "previous" / self.root.name):
            if _version_of(self.kind, before) != self.old:
                continue
            if self.root.exists():
                if _swap(before, self.root):
                    return
                (self.work / "failed").mkdir(exist_ok=True)
                _move(self.root, self.work / "failed" / self.root.name)
            _move(before, self.root)
            return
        raise FileNotFoundError(2, "it is no longer there")

    def after_sign_in(self, seconds: float) -> int:
        """The computer went off in the middle: finish the update, or bring the old version back.

        Windows calls this at the next sign-in. On a Mac, the app's launcher does when someone opens the app.
        """
        if _version_of(self.kind, self.root) not in ("", self.old, self.new):
            with contextlib.suppress(OSError):
                self.note("done")  # Someone installed another version by hand since then. Its files are the right ones.
            _set_run_once(None)
            return 0
        if self.plan.get("state") == "starting":
            if read_json(self.work / "confirmed.json").get("version") == self.new or self.works(seconds):
                return self.went_well()
            return self.go_back(f"Version {self.new} did not start properly", self.put_back_from_folder)
        return self.go_back(f"The update to version {self.new} was interrupted", self.put_back_from_folder)

    def replace(self, seconds: float) -> int:
        settings = config_path()
        replacement = _Replacement(self.plan, self.work)
        problem = f"Version {self.new} did not start properly"
        try:
            if settings.is_file():
                write_bytes_atomic(self.work / "settings-before.json", settings.read_bytes())
            if is_newer(self.old, self.new):
                keep_settings_copy()  # here, because the app is closed now and saves nothing more
            self.note("replacing")
            _set_run_once(_helper_command(self.work))
            replacement.put_new_in()
            self.note_opening()
            if self.works(seconds):
                return self.went_well()
        except Exception as exc:  # noqa: BLE001 - whatever went wrong, the old version has to come back
            problem = f"The new files could not be put in place ({getattr(exc, 'strerror', None) or exc})"
        return self.go_back(problem, replacement.put_old_back)


def own_plan() -> Path:
    """Return the plan this helper copy was made for. It is found by place, to keep the command for Windows short."""
    helper = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parents[1]
    return helper.parent / "plan.json"


def finish_update(
    plan_path: Path,
    *,
    open_it: Callable[[str, Path], subprocess.Popen[bytes]] = open_app,
    close_seconds: float = CLOSE_SECONDS,
    start_seconds: float = START_SECONDS,
) -> int:
    """Run as the helper: wait for the app to close, replace it, and go back if the new version does not start."""
    if not plan_path.is_file():
        return 2
    if read_json(plan_path).get("state") not in ("ready", "replacing", "starting"):
        _set_run_once(None)  # It was over already. Only the tidying up was cut off, and the app does that.
        return 0
    run = _Helper(plan_path, open_it)
    cut_off = run.plan["state"] != "ready"
    if cut_off:
        run.take_over()
    else:
        with contextlib.suppress(OSError):
            run.note("ready")
        if not _wait(lambda: not is_running(int(run.plan["app_pid"])), close_seconds):
            return run.finish(ok=False, message="Ally Companion did not close, so nothing was changed.", reopen=False)
    lease = None
    try:
        problem = "Another task was still running"
        try:
            lease = _hold_other_tasks(min(close_seconds, 20.0) if cut_off else close_seconds)
        except OSError as exc:
            problem = f"The update could not be started ({exc.strerror or exc})"
        if cut_off:
            return run.after_sign_in(start_seconds)  # even without the lock: the app may not work as it is
        if lease is None:
            return run.finish(ok=False, message=f"{problem}, so nothing was changed. Update again later.")
        if not _wait(lambda: not other_windows(), 5):
            return run.finish(ok=False, message=f"{_OPEN_TWICE} Nothing was changed.")
        return run.replace(start_seconds)
    finally:
        if lease is not None:
            lease.release()
