"""Opens the app on Windows the way a person does, and counts the windows that can be seen.

    python packaging/try_one_window.py                 through "Launch Ally Companion.cmd"
    python packaging/try_one_window.py --hidden-desktop  on a desktop of its own, so nothing shows on the screen

It uses a copy of the app and settings of its own in a temporary folder, and removes both.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes import wintypes
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HIDDEN = "--hidden-desktop" in sys.argv[1:]
CONSOLES = ("ConsoleWindowClass", "CASCADIA_HOSTING_WINDOW_CLASS", "PseudoConsoleWindow")
user32 = ctypes.WinDLL("user32", use_last_error=True)
LOOK = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
user32.CreateDesktopW.restype = wintypes.HANDLE
user32.CreateDesktopW.argtypes = (wintypes.LPCWSTR, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p)
user32.EnumDesktopWindows.argtypes = (wintypes.HANDLE, LOOK, wintypes.LPARAM)
user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.IsWindowVisible.argtypes = (wintypes.HWND,)
user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
for name in ("GetWindowTextW", "GetClassNameW"):
    getattr(user32, name).argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)

failed = 0


def check(what: str, ok: bool, more: object = "") -> None:
    global failed
    failed += not ok
    print(f"{'ok' if ok else 'FAILED'}: {what} {more if not ok else ''}".rstrip(), flush=True)


def windows(desktop: int | None) -> dict[int, tuple[str, str]]:
    found = {}

    def look(hwnd: int, _extra: int) -> bool:
        text, kind = ctypes.create_unicode_buffer(200), ctypes.create_unicode_buffer(200)
        user32.GetWindowTextW(hwnd, text, 200)
        user32.GetClassNameW(hwnd, kind, 200)
        # A minimized window counts as well. Without a screen Windows calls none of them visible, but each still knows it.
        if user32.IsWindowVisible(hwnd) or (HIDDEN and user32.GetWindowLongW(hwnd, -16) & 0x10000000):
            found[hwnd] = (kind.value, text.value)
        return True

    user32.EnumDesktopWindows(desktop, LOOK(look), 0)
    return found


def programs(folder: Path) -> list[str]:
    """Every running program that was started with something from this folder."""
    script = (
        "Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and"
        f" $_.CommandLine.ToLower().Contains('{str(folder).lower()}') }} | ForEach-Object {{ \"$($_.ProcessId) $($_.Name) $($_.CommandLine -replace '^.*?exe\"? ', '')\" }}"
    )
    done = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, text=True, timeout=60,
        check=False, creationflags=subprocess.CREATE_NO_WINDOW,
    )
    # Edge's own crash reporter is there because of the empty user folder, and stays a while on its own.
    return [line for line in done.stdout.splitlines() if line and "--type=crashpad-handler" not in line]


def main() -> int:
    base = Path(tempfile.mkdtemp(prefix="ally_one_window_")).resolve()
    app, start, settings = base / "AllyCompanion" / "app", base / "AllyCompanion" / "start", base / "settings"
    for part in ("src", "launchers", "setup"):
        shutil.copytree(ROOT / part, app / part, ignore=shutil.ignore_patterns("__pycache__"))
    settings.mkdir()
    (settings / "config.json").write_text('{"mode": "remote_ssh", "host": ""}', encoding="utf-8")
    env = {**os.environ, "ALLY_COMPANION_CONFIG_DIR": str(settings), "ALLY_COMPANION_DISABLE_PYWEBVIEW": "1", "LOCALAPPDATA": str(base)}
    about, desktop = subprocess.STARTUPINFO(), None
    if HIDDEN:
        desktop = user32.CreateDesktopW("ally_one_window", None, None, 0, 0x10000000, None)
        if not desktop:
            raise ctypes.WinError(ctypes.get_last_error())
    before = windows(desktop)

    def new() -> dict[int, tuple[str, str]]:
        return {h: w for h, w in windows(desktop).items() if h not in before}

    def watch(seconds: float, *, until_app: bool = False, quiet_after: float = 0) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
        """Return the app's windows and every command window that was there after so many seconds."""
        begin, consoles, mine = time.monotonic(), set(), []
        while time.monotonic() - begin < seconds:
            now = new().values()
            if time.monotonic() - begin >= quiet_after:
                consoles |= {w for w in now if w[0] in CONSOLES}
            mine = [w for w in now if w[0].startswith("Chrome_WidgetWin") and w[1] == "Ally Companion"]
            if until_app and mine:
                break
            time.sleep(0.05)
        return mine, sorted(consoles)

    sys.path.insert(0, str(app / "src"))
    from ally_companion import own_program

    def open_it(how: str) -> None:
        if how == "program":
            command = [str(start / "Ally Companion.exe"), str(start / "start.pyw")]
        else:
            command = ["cmd.exe", "/d", "/c", str(app / own_program.CMD)]
        # On a hidden desktop Windows Terminal could still take over a new command window and show it, so there it gets none.
        flags = subprocess.CREATE_NO_WINDOW if HIDDEN else subprocess.CREATE_NEW_CONSOLE
        if HIDDEN:
            _on_desktop(command, env, flags)
        else:
            subprocess.Popen(command, env=env, cwd=base, creationflags=flags, startupinfo=about)

    try:
        made = own_program.make(app)
        check("the program with the app's name is made", made is not None and made.is_file())
        for how in ("launcher", "program"):
            open_it(how)
            # The launcher is a command file, so its own window is there until it has started the app.
            soon = 5 if how == "launcher" else 0
            mine, consoles = watch(60, until_app=True, quiet_after=60 if soon else 0)
            check(f"{how}: the app opens", len(mine) == 1, new())
            mine, more = watch(8)
            check(f"{how}: one window and no command window", len(mine) == 1 and not consoles and not more, (new(), consoles, more))
            if HIDDEN:
                print("not tried here: opening it again, because that needs a window that is really visible")
            else:
                open_it(how)
                mine, consoles = watch(12, quiet_after=soon)
                check(f"{how}: opened again, it is still one window", len(mine) == 1 and not consoles, (new(), consoles))
            for hwnd, (kind, title) in new().items():
                if kind.startswith("Chrome_WidgetWin") and title == "Ally Companion":
                    user32.PostMessageW(hwnd, 0x10, 0, 0)  # what the X does
            left = programs(base)
            end = time.monotonic() + 40
            while left and time.monotonic() < end:
                time.sleep(1)
                left = programs(base)
            check(f"{how}: closing the window ends everything", not left, left)
        main_py = app / "src" / "ally_companion" / "__main__.py"
        check("nothing was written beside the app", main_py.is_file() and not list(app.rglob("__pycache__")))
    finally:
        for line in programs(base):  # only what this script started has this folder in its command
            subprocess.run(["taskkill", "/PID", line.split()[0], "/F"], capture_output=True, check=False, creationflags=subprocess.CREATE_NO_WINDOW)
        time.sleep(1)
        shutil.rmtree(base, ignore_errors=True)
    print("ALL OK" if not failed else f"{failed} FAILED")
    return 1 if failed else 0


class _Startup(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR), ("title", wintypes.LPWSTR),
        *((n, wintypes.DWORD) for n in ("x", "y", "w", "h", "cx", "cy", "fill", "flags")),
        ("show", wintypes.WORD), ("more", wintypes.WORD), ("more2", ctypes.c_void_p),
        ("i", wintypes.HANDLE), ("o", wintypes.HANDLE), ("e", wintypes.HANDLE),
    ]


class _Started(ctypes.Structure):
    _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE), ("pid", wintypes.DWORD), ("tid", wintypes.DWORD)]


def _on_desktop(command: list[str], env: dict[str, str], flags: int) -> None:
    """Python cannot name the desktop a program starts on, so this asks Windows itself. What the program starts stays there."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    about, started = _Startup(desktop="ally_one_window"), _Started()
    about.cb = ctypes.sizeof(about)
    block = ctypes.create_unicode_buffer("".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0")
    line = ctypes.create_unicode_buffer(subprocess.list2cmdline(command))
    if not kernel.CreateProcessW(None, line, None, None, False, flags | 0x400, block, None, ctypes.byref(about), ctypes.byref(started)):
        raise ctypes.WinError(ctypes.get_last_error())
    kernel.CloseHandle(wintypes.HANDLE(started.process))
    kernel.CloseHandle(wintypes.HANDLE(started.thread))


if __name__ == "__main__":
    raise SystemExit(main())
