"""The app opens in one window: no command window beside it, and nothing hidden stays when it is closed."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from ally_companion import update_helper, windowless
from ally_companion.web import native_window

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src" / "ally_companion"
MAC_ONLY = {"macos_app.py", "capabilities.py", "computers.py", "updates.py"}  # codesign, open and the like


class NoBlackWindowTests(unittest.TestCase):
    def test_every_program_the_app_starts_on_windows_gets_no_window(self) -> None:
        """The app has no command window that a program could share, so each would open one of its own."""
        missing = []
        for path in SOURCE.rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if not isinstance(node, ast.Call) or ast.unparse(node.func) not in ("subprocess.run", "subprocess.Popen", "subprocess.check_output"):
                    continue
                text = ast.unparse(node)
                if any(k.arg == "creationflags" or k.arg is None for k in node.keywords):
                    continue
                if path.name in MAC_ONLY and "powershell" not in text.lower():
                    continue
                if "--app={url}" in text or "INSTALLER_ASSET" in text:  # a browser and the installer have windows, not a console
                    continue
                missing.append(f"{path.name}:{node.lineno} {text[:80]}")
        self.assertEqual(missing, [])

    def test_the_launcher_only_starts_the_windowless_way(self) -> None:
        text = (ROOT / "launchers" / "Launch Ally Companion.cmd").read_text(encoding="utf-8")
        self.assertIn('set "START=%ROOT%\\src\\ally_companion\\windowless.py"', text)
        self.assertEqual(text.count('"%START%" %*'), 3)
        self.assertNotIn("-m ally_companion", text)


class StartTests(unittest.TestCase):
    """With a made-up app that writes down how it was started."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.package = self.base / "AllyCompanion" / "app" / "src" / "ally_companion"
        self.package.mkdir(parents=True)
        shutil.copy(SOURCE / "windowless.py", self.package)
        self.said = self.base / "said.json"

    def app(self, more: str = "") -> None:
        (self.package / "__main__.py").write_text(
            "import ctypes, json, os, sys\n"
            "console = ctypes.windll.kernel32.GetConsoleWindow() if os.name == 'nt' else 0\n"
            f"temp = {str(self.said)!r} + '.tmp'\n"
            "with open(temp, 'w') as fh:\n"
            "    json.dump({'args': sys.argv[1:], 'console': console, 'cwd': os.getcwd(), 'path': os.environ['PYTHONPATH']}, fh)\n"
            f"os.replace(temp, {str(self.said)!r})\n" + more,
            encoding="utf-8",
        )

    def told(self) -> dict[str, object]:
        end = time.monotonic() + 30
        while not self.said.is_file() and time.monotonic() < end:
            time.sleep(0.05)
        return json.loads(self.said.read_text())

    def test_both_places_find_the_app(self) -> None:
        app = str(self.base / "AllyCompanion" / "app")
        self.assertEqual(windowless.app_folder(str(self.package)), app)
        self.assertEqual(windowless.app_folder(str(self.base / "AllyCompanion" / "start")), app)
        self.assertEqual(windowless.app_folder(str(SOURCE)), str(ROOT))

    def test_the_app_starts_without_a_console_and_outside_its_folder(self) -> None:
        self.app()
        done = subprocess.run([sys.executable, str(self.package / "windowless.py"), "--demo"], timeout=60, check=False)
        self.assertEqual(done.returncode, 0)
        told = self.told()
        self.assertEqual((told["args"], told["console"]), (["web", "--app", "--demo"], 0))
        self.assertEqual(os.path.normcase(str(told["cwd"])), os.path.normcase(self.base / "AllyCompanion"))
        self.assertEqual(os.path.normcase(str(told["path"])), os.path.normcase(self.package.parent))

    def _watch(self) -> tuple[int, list[str]]:
        shown: list[str] = []
        with mock.patch.object(windowless, "HERE", str(self.package)), mock.patch.object(windowless, "show_problem", shown.append), \
                mock.patch.object(windowless, "app_folder", lambda: str(self.package.parents[1])), \
                mock.patch.object(windowless, "WATCH_SECONDS", 2 if "sleep" in (self.package / "__main__.py").read_text() else 30):
            return windowless.watch([]), shown

    def test_a_start_that_fails_is_shown(self) -> None:
        self.app("raise SystemExit('The settings file is damaged.')\n")
        code, shown = self._watch()
        self.assertEqual(code, 1)
        self.assertEqual(len(shown), 1)
        self.assertIn("could not open", shown[0])
        self.assertIn("The settings file is damaged.", shown[0])

    def test_a_good_start_shows_nothing(self) -> None:
        self.app()
        self.assertEqual(self._watch(), (0, []))
        self.app("import time; time.sleep(4)\n")
        begin = time.monotonic()
        self.assertEqual(self._watch(), (0, []))
        self.assertLess(time.monotonic() - begin, 3.9, "it does not stay as long as the app does")
        time.sleep(2.5)


class EndsWithItsWindowTests(unittest.TestCase):
    def _wait(self, closed: list[bool], busy: list[bool], had: bool = True) -> int:
        states, answers, looks = iter(closed), iter(busy), [0]

        def is_closed() -> bool:
            looks[0] += 1
            return next(states, closed[-1])

        native_window._wait_until_closed(is_closed, lambda: next(answers, False), lambda: had, poll_seconds=0)
        return looks[0]

    def test_it_waits_for_the_page_and_for_work(self) -> None:
        self.assertEqual(self._wait([False, False, True, False, True, True, True], []), 7)
        self.assertGreater(self._wait([True], [True, True, True]), 4)

    def test_a_page_that_never_opens_is_not_waited_for_forever(self) -> None:
        self.assertLess(self._wait([False], [], had=False), 200)

    def test_opened_again_the_open_window_comes_forward(self) -> None:
        with mock.patch.object(native_window.sys, "platform", "win32"), mock.patch.object(native_window.time, "sleep"):
            for others, shows, expected in ((False, True, False), (True, True, True), (True, False, False)):
                with (
                    mock.patch.object(update_helper, "other_windows", return_value=others),
                    mock.patch.object(native_window, "_show_windows_app_window", return_value=shows) as show,
                    mock.patch.object(native_window.socket, "socket", side_effect=AssertionError),
                ):
                    self.assertEqual(native_window.show_running_app(), expected)
                    self.assertEqual(show.called, others, "a window that is left without its app is not brought back")


if __name__ == "__main__":
    unittest.main()
