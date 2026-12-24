"""A program file with the app's name, for the app as it is installed on a handheld.

There the app starts from a .cmd file. Lists of programs, such as the one in Armoury Crate SE, only show Start menu
shortcuts that lead to an .exe, and only one for each .exe. So beside the ``app`` folder this makes ``start``:

- ``Ally Companion.exe``, a copy of the small signed program that Python itself puts into every virtual environment
- ``pyvenv.cfg``, which tells that program where Python is
- ``start.pyw``, which opens the .cmd file, exactly as a double click on it does

The app makes them itself when it opens there, with the rights of that user. Nothing here runs through SSH, where it could
have more rights than the programs that can change these files.

``start`` is not inside ``app``, because an update or an earlier version replaces that folder as a whole. The shortcut on
the desktop still leads to the .cmd file. It also works when Python is gone, and the app then makes all of this again.
"""

from __future__ import annotations

import contextlib
import os
import struct
import subprocess
import sys
import threading
import venv
from pathlib import Path

from .macos_app import generate_icon_png

NAME = "Ally Companion"
CMD = Path("launchers") / "Launch Ally Companion.cmd"
SHORTCUT_SCRIPT = Path("launchers") / "install_windows_shortcut.ps1"

_START = '''"""Opens Ally Companion. Made by the app, which also renews it."""
import os

here = os.path.dirname(os.path.abspath(__file__))
os.environ.pop("__PYVENV_LAUNCHER__", None)
os.chdir(here)  # the app keeps this folder. Windows would not let an update rename one inside "app"
os.startfile(os.path.join(os.path.dirname(here), "app", "launchers", "Launch Ally Companion.cmd"), show_cmd=7)
'''


def _python_home() -> Path:
    return Path(getattr(sys, "_base_executable", "") or sys.executable).resolve().parent


def _python_starter() -> Path | None:
    """The program from Python's own ``venv`` module: it has no window, and is signed like Python itself."""
    folder = Path(venv.__file__).parent / "scripts" / "nt"
    return next((folder / name for name in ("venvwlauncher.exe", "pythonw.exe") if (folder / name).is_file()), None)


def _icon() -> bytes:
    png = generate_icon_png(256)
    return struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", 0, 0, 0, 0, 1, 32, len(png), 22) + png


def _settings(home: Path) -> str:
    return f"home = {home}\ninclude-system-site-packages = false\n"


def _is_current(folder: Path, home: Path) -> bool:
    try:
        return (
            (folder / f"{NAME}.exe").is_file() and (home / "pythonw.exe").is_file()
            and (folder / "pyvenv.cfg").read_text(encoding="utf-8") == _settings(home)
            and (folder / "start.pyw").read_text(encoding="utf-8") == _START
        )
    except (OSError, ValueError):
        return False


def _works(program: Path) -> bool:
    try:
        done = subprocess.run(
            [str(program), "-I", "-S", "-c", "raise SystemExit(7)"], timeout=30, check=False, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return done.returncode == 7


def _is_really_there(program: Path) -> bool:
    """Windows gives Python from the Microsoft Store a private copy of new files here, which no shortcut can find."""
    return os.path.normcase(os.path.realpath(program)) == os.path.normcase(program)


def make(app_dir: Path) -> Path | None:
    """Make the program file, or renew it if Python has moved. Return None if that is not possible here.

    Then the shortcut goes on leading to the .cmd file, which works without any of this.
    """
    home, starter = _python_home(), _python_starter()
    if os.name != "nt" or not (app_dir / CMD).is_file():
        return None
    folder = app_dir.parent / "start"
    program = folder / f"{NAME}.exe"
    if _is_current(folder, home) and _is_really_there(program):
        return program
    try:
        if starter is None or not (home / "pythonw.exe").is_file():
            raise OSError("this Python has no starter")
        folder.mkdir(exist_ok=True)
        (folder / f"{NAME}.ico").write_bytes(_icon())
        (folder / "start.pyw").write_text(_START, encoding="utf-8", newline="\n")
        content = starter.read_bytes()
        if not program.is_file() or program.read_bytes() != content:
            program.write_bytes(content)
        (folder / "pyvenv.cfg").write_text(_settings(home), encoding="utf-8", newline="\n")
        if _is_really_there(program) and _works(program):
            return program
    except OSError:
        pass
    with contextlib.suppress(OSError):
        program.unlink(missing_ok=True)  # the shortcut script takes the .cmd file when this is not there
    return None


def _start_menu() -> Path | None:
    roaming = os.environ.get("APPDATA", "")
    return Path(roaming) / "Microsoft" / "Windows" / "Start Menu" / "Programs" if roaming else None


def _leads_to(shortcut: Path, end: str) -> bool:
    data = shortcut.read_bytes().lower()
    return end.lower().encode("ascii") in data or end.lower().encode("utf-16-le") in data


def _opens_minimized(shortcut: Path) -> bool:
    """Read how a shortcut opens its program: 4 bytes at a fixed place, where 7 means minimized."""
    return shortcut.read_bytes()[60:64] == b"\x07\0\0\0"


def _desktop() -> Path | None:
    """The desktop's folder, which can be inside OneDrive."""
    if sys.platform != "win32":
        return None
    import winreg

    with contextlib.suppress(OSError), winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
    ) as key:
        return Path(os.path.expandvars(str(winreg.QueryValueEx(key, "Desktop")[0])))
    return None


def _write_shortcut(app_dir: Path, *options: str) -> bool:
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(app_dir / SHORTCUT_SCRIPT), *options],
        timeout=60, check=False, capture_output=True, stdin=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return done.returncode == 0


def _give_desktop_shortcut_its_icon(app_dir: Path) -> bool:
    """The shortcut on the desktop is made before there is an icon file, and a .cmd file has no icon of its own."""
    desktop = _desktop()
    shortcut = desktop / f"{NAME}.lnk" if desktop else None
    if shortcut is None or not shortcut.is_file() or not (app_dir.parent / "start" / f"{NAME}.ico").is_file():
        return False
    if not _leads_to(shortcut, f"\\AllyCompanion\\app\\launchers\\{CMD.name}") or _leads_to(shortcut, f"\\start\\{NAME}.ico"):
        return False
    return _write_shortcut(app_dir, "-DesktopOnly", "-DesktopDir", str(desktop))


def renew(app_dir: Path | None = None) -> bool:
    """Let the app's Start menu shortcut lead to the program file. Return whether a shortcut was changed.

    Only for the copy in ``%LOCALAPPDATA%\\AllyCompanion\\app``, and only a shortcut to that copy. Setup.exe makes one of the
    same name for its own copy, and who deleted the shortcut does not want it back.
    """
    here = app_dir or Path(__file__).resolve().parents[2]
    local, menu = os.environ.get("LOCALAPPDATA", ""), _start_menu()
    if os.name != "nt" or getattr(sys, "frozen", False) or not local or menu is None:
        return False
    if os.path.normcase(here) != os.path.normcase(Path(local).resolve() / "AllyCompanion" / "app"):
        return False
    shortcut = menu / f"{NAME}.lnk"
    try:
        if not shortcut.is_file():
            return _give_desktop_shortcut_its_icon(here)
        to_program = _leads_to(shortcut, f"\\AllyCompanion\\start\\{NAME}.exe")
        if not to_program and not _leads_to(shortcut, f"\\AllyCompanion\\app\\launchers\\{CMD.name}"):
            return False
        changed = False
        if to_program != (make(here) is not None) or (to_program and _opens_minimized(shortcut)):
            changed = _write_shortcut(here, "-StartMenuOnly", "-ProgramsDir", str(menu))
        return _give_desktop_shortcut_its_icon(here) or changed
    except (OSError, subprocess.SubprocessError):
        return False


def renew_soon() -> None:
    """The same beside the start of the app, which never waits for it."""
    if os.name == "nt":
        threading.Thread(target=renew, name="own-program", daemon=True).start()


__all__ = ["make", "renew", "renew_soon"]
