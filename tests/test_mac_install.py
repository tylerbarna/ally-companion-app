"""Installing the Mac app: what a beginner reads, and what is left behind when it goes wrong."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from ally_companion import macos_app
from ally_companion.config import CompanionConfig
from ally_companion.web.server import create_server


class MacInstallTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.apps = self.root / "Applications"

    def _old_app(self) -> Path:
        app = self.apps / macos_app.APP_NAME
        app.mkdir(parents=True)
        (app / "old.txt").write_text("the copy that works", encoding="utf-8")
        return app

    def test_a_failed_build_keeps_the_old_app(self) -> None:
        app = self._old_app()
        with (
            mock.patch.object(macos_app, "generate_icns_bytes", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            macos_app.build_macos_app_bundle(self.apps, repo_root=REPO_ROOT)
        self.assertEqual((app / "old.txt").read_text(encoding="utf-8"), "the copy that works")
        self.assertEqual([p.name for p in self.apps.iterdir()], [macos_app.APP_NAME])

    def test_a_new_app_replaces_the_old_one_and_leaves_nothing_else(self) -> None:
        app = self._old_app()
        macos_app.build_macos_app_bundle(self.apps, repo_root=REPO_ROOT)
        self.assertFalse((app / "old.txt").exists())
        self.assertTrue((app / "Contents" / "Info.plist").is_file())
        self.assertEqual([p.name for p in self.apps.iterdir()], [macos_app.APP_NAME])

    def _start_downloaded_app(self, answer: str, *, update_waiting: bool = False) -> list[str]:
        """Run the .app's own start script in an empty home folder, with stand-ins for macOS' dialogs and for Python."""
        out = macos_app.build_macos_app_bundle(self.apps, repo_root=REPO_ROOT)
        log, tools = self.root / "log.txt", self.root / "tools"
        log.unlink(missing_ok=True)
        tools.mkdir(exist_ok=True)
        if update_waiting:
            (self.apps / ".ally-companion-update").mkdir()
        for name, body in {
            "osascript": f'echo "dialog" >> "{log}"; echo "button returned:{answer}"',
            "open": f'echo "open $1" >> "{log}"',
        }.items():
            (tools / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            (tools / name).chmod(0o755)
        launcher = Path(out["launcher_path"])
        # Every place Python could be in becomes one that is controlled here, and the app itself is not started.
        script = launcher.read_text(encoding="utf-8").replace("/opt/homebrew/bin/python3", str(tools / "fake-python"))
        script = "\n".join(
            line for line in script.splitlines() if not line.startswith(("    /usr/local", "    /Library", "    /opt/anaconda3"))
        ).replace("command -v python3", "true")
        launcher.write_text(script + "\n", encoding="utf-8")
        env = {"HOME": str(self.root / "home"), "PATH": f"{tools}:/usr/bin:/bin"}
        subprocess.run([str(launcher)], env=env, capture_output=True, timeout=30, check=False)
        return log.read_text(encoding="utf-8").splitlines() if log.is_file() else []

    @unittest.skipUnless(sys.platform == "darwin", "the start script of the Mac app")
    def test_the_downloaded_app_gets_its_parts_before_the_first_window(self) -> None:
        tools = self.root / "tools"
        tools.mkdir()
        (tools / "fake-python").write_text(
            f'#!/bin/sh\n[ "$1" = -c ] || echo "$3" >> "{self.root / "log.txt"}"\n', encoding="utf-8"
        )
        (tools / "fake-python").chmod(0o755)
        self.assertEqual(self._start_downloaded_app("Download"), ["prepare-mac-app", "web"])
        # A question here would keep a new version from showing that it works, and the update would be undone.
        self.assertEqual(self._start_downloaded_app("Download", update_waiting=True), ["web"])

    @unittest.skipUnless(sys.platform == "darwin", "the start script of the Mac app")
    def test_without_python_the_app_offers_the_page_to_get_it(self) -> None:
        self.assertEqual(
            self._start_downloaded_app("Open python.org"), ["dialog", "open https://www.python.org/downloads/"]
        )
        self.assertEqual(self._start_downloaded_app("Close"), ["dialog"])

    def test_the_first_start_downloads_only_after_a_yes(self) -> None:
        asked: list[str] = []

        def run(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            asked.append(command[-1])
            return subprocess.CompletedProcess(command, 0, stdout=f"button returned:{answer}\n", stderr="")

        for answer, works, expected, dialogs in (
            ("Not Now", True, False, 1),
            ("Download", True, True, 1),
            ("Download", False, False, 2),
        ):
            asked.clear()
            with (
                self.subTest(answer=answer, works=works),
                mock.patch.object(macos_app.sys, "platform", "darwin"),
                mock.patch.dict(os.environ, {"ALLY_COMPANION_SKIP_WINDOW_SUPPORT": ""}),
                mock.patch.object(macos_app.subprocess, "run", side_effect=run),
                mock.patch.object(macos_app.subprocess, "Popen") as waiting,
                mock.patch.object(macos_app, "install_window_support", return_value={"ok": works}) as install,
            ):
                self.assertEqual(macos_app.prepare_first_start(), expected)
                self.assertEqual(install.called, answer == "Download")
                self.assertEqual(waiting.return_value.terminate.called, answer == "Download")
                self.assertEqual(len(asked), dialogs)
        self.assertIn("browser window", asked[-1])

    def test_an_installed_app_knows_it_is_installed_wherever_it_is(self) -> None:
        self.assertIsNone(macos_app.running_app_bundle())
        inside = self.apps / macos_app.APP_NAME / "Contents" / "Resources" / "app" / "src" / "ally_companion" / "macos_app.py"
        with mock.patch.object(macos_app, "__file__", str(inside)):
            found = macos_app.running_app_bundle()
        self.assertEqual(found, (self.apps / macos_app.APP_NAME).resolve())

    def test_it_says_so_when_the_window_could_not_be_set_up(self) -> None:
        said: list[str] = []
        for result, expected in (({"ok": True}, False), ({"ok": False, "error": "no internet"}, True)):
            with mock.patch.object(macos_app, "install_window_support", return_value=result):
                out = macos_app.install_mac_app(self.apps, register=False, own_window=True, say=said.append)
            self.assertIn("Ally Companion is installed.", out["message"])
            self.assertEqual("open in a browser window for now" in out["message"], expected)
        self.assertIn("longer on slow internet", said[1])

    @unittest.skipUnless(sys.platform == "darwin", "the Mac app's own Python folder")
    def test_installing_again_repairs_the_private_python_folder(self) -> None:
        # Homebrew removes the old Python when it updates, which leaves dead links in the folder made from it.
        bin_dir = self.root / ".local" / "share" / "ally-companion" / "venv" / "bin"
        bin_dir.mkdir(parents=True)
        for name in ("python", "python3", f"python3.{sys.version_info.minor}"):
            (bin_dir / name).symlink_to(self.root / "removed" / "python3")
        real_run = subprocess.run

        def run(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
            if "pip" in args or "ensurepip" in args:  # no downloads in a test
                return subprocess.CompletedProcess(args, 0, "", "")
            return real_run([*args, "--without-pip"] if "venv" in args else args, **kwargs)

        with mock.patch.object(Path, "home", return_value=self.root), mock.patch("subprocess.run", side_effect=run):
            out = macos_app.install_window_support()
        self.assertEqual(out, {"ok": True})
        self.assertEqual(real_run([str(bin_dir / "python"), "-c", "pass"], check=False).returncode, 0)

    @unittest.skipUnless(sys.platform == "darwin", "runs the Mac installer")
    def test_the_installer_speaks_plainly_when_it_works_and_when_it_fails(self) -> None:
        # Not ~/Applications of the pretend home, because that would register the test app with macOS.
        self.apps = self.root / "elsewhere"
        blocked = self.root / "blocked"
        blocked.write_text("a file where the folder should be", encoding="utf-8")
        for target, code, expected in (
            (self.apps, 0, "Ally Companion is installed."),
            (blocked, 1, "Ally Companion was not installed."),
        ):
            with self.subTest(target=target.name):
                got = subprocess.run(
                    ["/bin/bash", str(REPO_ROOT / "launchers" / "Install Mac App.command")],
                    capture_output=True, text=True, timeout=60, check=False, stdin=subprocess.DEVNULL,
                    env={
                        **os.environ, "HOME": str(self.root), "ALLY_COMPANION_MAC_APPS_DIR": str(target),
                        "ALLY_COMPANION_SKIP_LSREGISTER": "1", "ALLY_COMPANION_SKIP_WINDOW_SUPPORT": "1",
                    },
                )
                self.assertEqual(got.returncode, code, got.stdout + got.stderr)
                self.assertIn(expected, got.stdout)
                self.assertNotRegex(got.stdout + got.stderr, r"Traceback|[{}]")

    @unittest.skipUnless(sys.platform == "darwin", "the button is only on a Mac")
    def test_the_wizard_button_reports_progress(self) -> None:
        go_on = threading.Event()
        self.addCleanup(go_on.set)

        def slow_install(apps_dir: Path, *, say, **_kw) -> dict:
            say("Getting the parts")
            go_on.wait(10)
            return {"ok": True, "message": f"installed in {Path(apps_dir).parent.name}"}

        with mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.root / "cfg")}):
            server, state = create_server(
                port=0, demo=True, cfg=CompanionConfig(mode="remote_ssh", host="handheld"), ssh_dir=self.root / "ssh"
            )
        self.addCleanup(state.cleanup)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{state.port}"

        def ask(path: str, body: dict | None = None) -> dict:
            req = urllib.request.Request(
                base + path, data=None if body is None else json.dumps(body).encode(),
                headers={"Origin": base, "X-Ally-Token": state.token, "Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read())

        def job_when(status: str, message: str = "") -> dict:
            for _ in range(100):
                job = next(j for j in ask("/api/jobs")["jobs"] if j["job_id"] == job_id)
                if job["status"] == status and message in str(job["message"]):
                    return job
                time.sleep(0.05)
            self.fail(f"the job never became {status}: {job}")

        env = {k: v for k, v in os.environ.items() if k != "ALLY_COMPANION_CONFIG_DIR"} | {"HOME": str(self.root)}
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(macos_app, "install_mac_app", side_effect=slow_install),
        ):
            job_id = ask("/api/setup/install-mac-app", {})["job"]["job_id"]
            job_when("running", "Getting the parts")
            go_on.set()
            self.assertEqual(job_when("completed")["result"]["message"], f"installed in {self.root.name}")


if __name__ == "__main__":
    unittest.main()
