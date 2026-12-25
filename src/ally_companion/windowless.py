"""Opens Ally Companion on Windows without a command window. Made by the app, which also renews the copy named start.pyw.

It runs from two places, so it may only use what comes with Python: here, started by "Launch Ally Companion.cmd", and as
``start.pyw`` beside the ``app`` folder, started by "Ally Companion.exe". Nobody sees an error without a command window,
so this stays for a moment and shows a message if the app ends right away.
"""

import ctypes
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WATCH = "--watch-start"
WATCH_SECONDS = 20


def app_folder(here=HERE):
    beside = os.path.join(os.path.dirname(here), "app")
    return beside if os.path.isdir(os.path.join(beside, "src", "ally_companion")) else os.path.dirname(os.path.dirname(here))


def python():
    """The Python that has the app's parts, without a window if it has such a program."""
    running = sys.executable
    if os.path.normcase(os.path.dirname(running)) == os.path.normcase(HERE):
        running = getattr(sys, "_base_executable", "") or running  # "Ally Companion.exe" only leads to the real one
    windowless = os.path.join(os.path.dirname(running), "pythonw.exe")
    return windowless if os.path.isfile(windowless) else running


def begin(command, **options):
    env = {k: v for k, v in os.environ.items() if k.upper() != "__PYVENV_LAUNCHER__"}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=os.path.join(app_folder(), "src"))
    return subprocess.Popen(
        command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        cwd=os.path.dirname(app_folder()),  # Windows does not let an update rename a folder that a program works in
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **options,
    )


def show_problem(text):
    ctypes.windll.user32.MessageBoxW(None, text, "Ally Companion", 0x10010)  # an error sign, in front of other windows


def watch(arguments):
    """Start the app and return its exit code if it ends right away, otherwise 0."""
    said = os.path.join(tempfile.gettempdir(), "ally-companion-start.txt")
    main = os.path.join(app_folder(), "src", "ally_companion", "__main__.py")
    try:
        with open(said, "wb") as errors:
            app = begin([python(), main, "web", "--app", *arguments], stderr=errors)
        if os.name == "nt":
            ctypes.windll.user32.AllowSetForegroundWindow(app.pid)
        code = app.wait(WATCH_SECONDS)
        with open(said, "rb") as errors:
            lines = errors.read().decode("utf-8", "replace").strip().splitlines()
    except subprocess.TimeoutExpired:
        return 0
    except OSError as exc:
        code, lines = 1, [str(exc)]
    if code:
        why = f"\n\n{lines[-1][:300]}" if lines else ""
        show_problem(f"Ally Companion could not open.{why}\n\nTry again. If that does not help, install Ally Companion again.")
    return code


def main(arguments):
    if arguments[:1] == [WATCH]:
        return watch(arguments[1:])
    if os.path.basename(sys.executable).lower() in ("python.exe", "py.exe"):
        begin([python(), os.path.abspath(__file__), WATCH, *arguments], stderr=subprocess.DEVNULL)
        return 0  # the command window that started this can close now
    return watch(arguments)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
