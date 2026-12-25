"""Standalone desktop window launcher with optional pywebview support and app-mode browser fallback."""

from __future__ import annotations

import contextlib
import ctypes
import importlib.util
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import webbrowser
from collections.abc import Callable
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

from ..app_command import NO_WINDOW, own_command
from ..config import config_dir
from ..macos_app import generate_icon_png, open_installed_app
from ..themes import backgrounds, clean_appearance


def has_pywebview() -> bool:
    """Return True when pywebview is installed and not disabled by environment override."""
    if os.environ.get("ALLY_COMPANION_DISABLE_PYWEBVIEW", "").strip() == "1":
        return False
    return importlib.util.find_spec("webview") is not None


def open_browser_app_window(
    url: str,
    *,
    width: int = 1280,
    height: int = 860,
) -> subprocess.Popen[bytes] | None:
    """Launch Edge, Chrome, or Brave in chromeless --app mode, falling back to system default browser."""
    candidates: list[str] = []
    if os.name == "nt":
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        candidates.extend([
            str(Path(pf86) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            str(Path(pf) / "Microsoft" / "Edge" / "Application" / "msedge.exe"),
            str(Path(pf) / "Google" / "Chrome" / "Application" / "chrome.exe"),
        ])
    elif os.name == "posix":
        candidates.extend([
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ])
    for name in ("msedge", "chrome", "chromium", "google-chrome"):
        found = shutil.which(name)
        if found:
            candidates.append(found)

    profile_dir = config_dir() / "browser-profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    win_w = max(800, int(width))
    win_h = max(600, int(height))

    for exe in candidates:
        if exe and os.path.isfile(exe):
            try:
                return subprocess.Popen([
                    exe,
                    f"--app={url}",
                    f"--user-data-dir={profile_dir}",
                    f"--window-size={win_w},{win_h}",
                    "--no-first-run",
                    "--no-default-browser-check",
                ])
            except OSError:
                continue

    webbrowser.open(url)
    return None


def _wait_until_closed(
    window_is_closed: Callable[[], bool], is_busy: Callable[[], bool], had_window: Callable[[], bool], *, poll_seconds: float = 1.0
) -> None:
    """Wait until the page is gone and no work is left. When none ever opens, there is nothing to wait for after two minutes."""
    closed_checks = looks = 0
    while closed_checks < 3 or is_busy():
        time.sleep(poll_seconds)
        looks += 1
        closed_checks = closed_checks + 1 if window_is_closed() or (looks > 120 and not had_window()) else 0


def _has_running_job(server: ThreadingHTTPServer) -> bool:
    state = getattr(server, "companion_state", None)
    if state is None or state.closing_for_update:
        return False
    # Moves, archives and save copies hold the lock without being listed as jobs.
    if state.lock_manager.is_locked():
        return True
    # A download ends with the page saving the file, so there is nothing to finish without the page.
    return any(
        job.status in ("queued", "running") and job.job_type != "transfer.fetch" for job in state.job_manager.list_recent(50)
    )


def quit_when_window_closes(
    proc: subprocess.Popen[bytes],
    *,
    window_is_closed: Callable[[], bool],
    is_busy: Callable[[], bool],
    poll_seconds: float = 1.0,
) -> None:
    """End the browser once its window is closed.

    On macOS a browser keeps running without windows, and Edge on Windows may do so too. Clicking the app icon would then
    reach that leftover copy, which answers with a blank browser window. Work in progress is allowed to finish first.
    """
    closed_checks = 0
    while proc.poll() is None:
        # A reload also closes the page, but it opens again right away.
        closed_checks = closed_checks + 1 if window_is_closed() else 0
        if closed_checks >= 3 and not is_busy():
            proc.terminate()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(10)
            return
        time.sleep(poll_seconds)


def end_program_soon(seconds: float = 25.0) -> None:
    """End this program even when a window or a download refuses to close, because an update waits for it."""
    timer = threading.Timer(seconds, os._exit, args=(0,))
    timer.daemon = True
    timer.start()


def _on_quit(server: ThreadingHTTPServer, close: Callable[[], object]) -> None:
    """Remember how to close this window when the app has to quit by itself."""
    state = getattr(server, "companion_state", None)

    def quit_app() -> None:
        end_program_soon()
        close()

    if state is not None:
        state.quit_app = quit_app


def _show_socket_path() -> Path:
    return config_dir() / "app.sock"


def _show_windows_app_window(title: str = "Ally Companion") -> bool:
    """Bring this app's window to the front on Windows, whether it is its own window or a browser app window."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    user32.EnumWindows.argtypes = [callback, ctypes.c_void_p]
    for name in ("IsWindowVisible", "IsIconic", "SetForegroundWindow"):
        getattr(user32, name).argtypes = [ctypes.c_void_p]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    for name in ("GetWindowTextW", "GetClassNameW"):
        getattr(user32, name).argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    found: list[int] = []

    def look(hwnd: int, _extra: int) -> bool:
        text, kind = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(64)
        user32.GetWindowTextW(hwnd, text, 64)
        user32.GetClassNameW(hwnd, kind, 64)
        # A folder window or a console can have the same title, so the kind of window has to fit as well.
        is_app = text.value == title and kind.value.startswith(("WindowsForms10.Window", "Chrome_WidgetWin"))
        if is_app and user32.IsWindowVisible(hwnd):
            found.append(hwnd)
        return not found

    user32.EnumWindows(callback(look), None)
    if not found:
        return False
    if user32.IsIconic(found[0]):
        user32.ShowWindow(found[0], 9)  # SW_RESTORE
    user32.SetForegroundWindow(found[0])
    return True


def show_or_open_app() -> None:
    """Bring the app to the front, or start it when it is not open."""
    if sys.platform == "win32":
        if not _show_windows_app_window():
            subprocess.Popen([*own_command(), "web", "--app"], close_fds=True, creationflags=NO_WINDOW)
    elif not show_running_app():
        open_installed_app()


def show_running_app() -> bool:
    """Bring an Ally Companion window that is already open to the front. Return False when there is none."""
    if sys.platform == "win32":
        from ..update_helper import other_windows

        # Another copy may be starting right now and have no window yet.
        for _ in range(20):
            if not other_windows():
                return False
            if _show_windows_app_window():
                return True
            time.sleep(0.25)
    if sys.platform != "darwin":
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(2)
            sock.connect(str(_show_socket_path()))
            sock.sendall(b"show\n")
            return sock.recv(8) == b"ok\n"
    except OSError:
        return False


def _listen_for_show(show: Callable[[], None]) -> socket.socket | None:
    """Let a second launch ask this one to come to the front. Only this user account can connect."""
    if sys.platform != "darwin":
        return None
    path = _show_socket_path()
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)  # Left behind by a copy that was force-quit; a live one was asked first.
        old_mask = os.umask(0o177)
        try:
            listener.bind(str(path))
        finally:
            os.umask(old_mask)
        listener.listen(4)
    except OSError:
        listener.close()
        return None

    def _serve() -> None:
        while True:
            try:
                conn, _addr = listener.accept()
            except OSError:
                return
            with conn, contextlib.suppress(OSError):
                conn.settimeout(2)
                if conn.recv(16).startswith(b"show"):
                    show()
                    conn.sendall(b"ok\n")

    threading.Thread(target=_serve, name="ally-app-show", daemon=True).start()
    return listener


class _WindowKeeper:
    """Keeps the program alive, with its window hidden, until work that was running at close time is done."""

    def __init__(self, window: Any, is_busy: Callable[[], bool], *, poll_seconds: float = 1.0) -> None:
        self._window = window
        self._is_busy = is_busy
        self._poll_seconds = poll_seconds
        self._lock = threading.Lock()
        self._hidden = False

    def on_closing(self) -> bool:
        """Return True to let the window close now."""
        if not self._is_busy():
            return True
        with self._lock:
            already_waiting, self._hidden = self._hidden, True
        self._window.hide()
        if not already_waiting:
            threading.Thread(target=self._close_when_idle, name="ally-app-finish", daemon=True).start()
        return False

    def _close_when_idle(self) -> None:
        while True:
            time.sleep(self._poll_seconds)
            with self._lock:
                if not self._hidden:
                    return
            if not self._is_busy():
                self._window.destroy()
                return

    def show(self) -> None:
        with self._lock:
            self._hidden = False
        self._window.restore()
        self._window.show()
        if sys.platform == "darwin":
            with contextlib.suppress(ImportError, AttributeError):
                import AppKit  # type: ignore[import-not-found]
                from PyObjCTools import AppHelper  # type: ignore[import-not-found]

                app = AppKit.NSApplication.sharedApplication()
                AppHelper.callAfter(app.activateIgnoringOtherApps_, True)


def _use_app_name_on_macos(title: str) -> None:
    """Show the app's name instead of "Python" in the menu bar."""
    with contextlib.suppress(ImportError, AttributeError, TypeError):
        from Foundation import NSBundle  # type: ignore[import-not-found]

        info = NSBundle.mainBundle().localizedInfoDictionary() or NSBundle.mainBundle().infoDictionary()
        info["CFBundleName"] = title


def _bring_back_on_dock_click(show: Callable[[], None]) -> None:
    """Show the window again when the app icon is clicked while the window is hidden.

    macOS does not start a second copy of an app that is already running. It asks the running one to reopen.
    """
    with contextlib.suppress(ImportError, AttributeError):
        import objc  # type: ignore[import-not-found]
        from webview.platforms import cocoa  # type: ignore[import-not-found]

        def reopen(_delegate: Any, _app: Any, _has_visible_windows: bool) -> bool:
            show()
            return True

        method = objc.selector(
            reopen, selector=b"applicationShouldHandleReopen:hasVisibleWindows:", signature=b"Z@:@Z"
        )
        objc.classAddMethods(cocoa.BrowserView.AppDelegate, [method])


def _computer_is_dark() -> bool:
    """Return True when this computer is set to dark. When it cannot be read, light, as a page would do."""
    if sys.platform == "win32":
        import winreg

        with contextlib.suppress(OSError), winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ) as key:
            return winreg.QueryValueEx(key, "AppsUseLightTheme")[0] == 0
    if sys.platform == "darwin":
        with contextlib.suppress(ImportError, AttributeError):
            from Foundation import NSUserDefaults  # type: ignore[import-not-found]

            return NSUserDefaults.standardUserDefaults().stringForKey_("AppleInterfaceStyle") == "Dark"
    return False


def _first_color(server: ThreadingHTTPServer) -> str:
    """Return the background of the chosen theme, so that the empty window does not flash white."""
    state = getattr(server, "companion_state", None)
    light, dark = backgrounds(clean_appearance(state.config_snapshot().appearance if state else None))
    return dark if _computer_is_dark() else light


def _show_window_color_on_macos(window: Any) -> None:
    """Let the window's color show through while the web view has no page. It would draw its own gray or white."""
    with contextlib.suppress(Exception):  # only looks: a changed library must never keep the window from opening
        from webview.platforms import cocoa  # type: ignore[import-not-found]

        cocoa.BrowserView.instances[window.uid].webview.setValue_forKey_(False, "drawsBackground")


def _run_native_window(url: str, *, server: ThreadingHTTPServer, title: str, width: int, height: int) -> int:
    """Show the console in the operating system's own web view until the window is closed."""
    import webview  # type: ignore[import-not-found]

    webview.settings["ALLOW_DOWNLOADS"] = True
    webview.settings["ALLOW_FILE_URLS"] = False
    if sys.platform == "darwin":
        _use_app_name_on_macos(title)

    threading.Thread(target=server.serve_forever, name="ally-companion-http", daemon=True).start()
    listener: socket.socket | None = None
    try:
        window = webview.create_window(
            title,
            url,
            width=max(900, int(width)),
            height=max(620, int(height)),
            min_size=(900, 620),
            text_select=True,
            background_color=_first_color(server),
        )
        keeper = _WindowKeeper(window, lambda: _has_running_job(server))
        _on_quit(server, window.destroy)
        window.events.closing += keeper.on_closing
        if sys.platform == "darwin":
            window.events.before_show += lambda: _show_window_color_on_macos(window)
        listener = _listen_for_show(keeper.show)
        if sys.platform == "darwin":
            _bring_back_on_dock_click(keeper.show)
        with tempfile.TemporaryDirectory() as icon_dir:
            icon = Path(icon_dir) / "icon.png"
            icon.write_bytes(generate_icon_png(256))
            # Private mode would clear the saved web data of every other Python app on this Mac.
            # The sign-in cookie lasts only for this session either way.
            webview.start(private_mode=False, icon=str(icon))
    finally:
        if listener is not None:
            listener.close()
            _show_socket_path().unlink(missing_ok=True)
        server.shutdown()
    # Reached only when the window opened and closed normally. After a failure the port stays open,
    # because the browser window that replaces this one uses the same server.
    server.server_close()
    return 0


def launch_native_or_app_window(
    url: str,
    *,
    server: ThreadingHTTPServer,
    title: str = "Ally Companion",
    width: int = 1280,
    height: int = 860,
    prefer_pywebview: bool = True,
) -> int:
    """Serve the local Web Console inside pywebview when available, or an --app browser window."""
    if prefer_pywebview and has_pywebview():
        try:
            return _run_native_window(url, server=server, title=title, width=width, height=height)
        except Exception as exc:  # noqa: BLE001 - pywebview raises its own error types
            print(f"Could not open the app's own window ({exc}). Using a browser window instead.", file=sys.stderr)

    def _launch_and_watch() -> None:
        time.sleep(0.25)
        started_at = time.monotonic()
        proc = open_browser_app_window(url, width=width, height=height)
        state = getattr(server, "companion_state", None)

        def is_closed() -> bool:
            return state is not None and state.all_pages_closed()

        def is_busy() -> bool:
            return _has_running_job(server)

        if proc is not None:
            _on_quit(server, lambda: (proc.terminate(), server.shutdown()))
            if sys.platform in ("darwin", "win32"):
                quit_when_window_closes(proc, window_is_closed=is_closed, is_busy=is_busy)
            proc.wait()
            if time.monotonic() - started_at > 3.0:
                while is_busy():
                    time.sleep(1)
                server.shutdown()
                return
        if sys.platform == "win32" and state is not None:
            # A browser that was open already has the page now. Nobody would see this program if it stayed after that.
            _wait_until_closed(is_closed, is_busy, state.had_a_page)
            server.shutdown()

    _on_quit(server, server.shutdown)
    threading.Thread(target=_launch_and_watch, name="ally-app-watcher", daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0
