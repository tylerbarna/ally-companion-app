"""A handheld with the installed app gets new versions from the computer, through the app's own update helper."""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion import __version__, provisioning, update_helper, updates
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from tests.test_updates import NEW, _GitHub
from tests.test_wave4b_sd_sync_provisioning import _SimulatedHandheldTransport

OLD = "98.0.0"


class InstalledHandheld(_SimulatedHandheldTransport):
    """Finds the app with the real script. ``goes`` is what the update helper there writes down after it began."""

    def __init__(self, appdata: Path, version: str) -> None:
        super().__init__()
        self.appdata, self.result, self.began = appdata, {"at": 1.0, "to": version, "ok": True}, []
        self.goes: dict[str, Any] = {"ok": True, "message": "fine"}
        self.sent: list[tuple[bytes, str]] = []
        self.said = '{"ok": true}'
        self.folder = appdata / "Programs" / "Ally Companion"
        package = self.folder / "_internal" / "src" / "ally_companion"
        package.mkdir(parents=True)
        (self.folder / "AllyCompanion.exe").write_bytes(b"")
        (package / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        return super().run_python(f"import os\nos.environ['LOCALAPPDATA'] = {str(self.appdata)!r}\n" + script, timeout)

    def upload_file(self, local_path: Any, remote_win_path: str, **_more: Any) -> dict[str, Any]:
        self.sent.append((Path(local_path).read_bytes(), remote_win_path))
        return {"ok": True}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        if "last-update.json" in script:
            return CommandResult(0, json.dumps(self.result), "")
        if "Join-Path $env:LOCALAPPDATA" in script:
            return CommandResult(0, "C:\\Users\\Player\\AppData\\Local\\AllyCompanion\n", "")
        self.began.append(script)
        self.result = {"at": 2.0, "to": self.new, **self.goes}
        return CommandResult(0, self.said, "")

    new = ""


@mock.patch.object(provisioning.time, "sleep", lambda _s: None)
class FromTheComputerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.github = _GitHub()
        self.addCleanup(self.github.close)
        self.github.publish(updates.INSTALLER_ASSET, b"the new installer")
        env = {"ALLY_COMPANION_UPDATE_SERVER": self.github.url, "ALLY_COMPANION_CONFIG_DIR": str(self.tmp / "cfg")}
        for patcher in (mock.patch.dict(os.environ, env), mock.patch.object(provisioning, "FIRST_WITHOUT_PYTHON", OLD)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def handheld(self, version: str) -> InstalledHandheld:
        there = InstalledHandheld(self.tmp / "appdata", version)
        there.new = NEW
        return there

    def update(self, there: InstalledHandheld, version: str = NEW, **more: Any) -> dict[str, Any]:
        return provisioning._update_program(there, {"folder": "C:\\Programs\\Ally Companion", "version": self.version(there)}, version, **more)

    def version(self, there: InstalledHandheld) -> str:
        return updates.version_in(there.folder / "_internal" / "src" / "ally_companion")

    def test_the_checked_installer_is_sent_and_the_apps_own_helper_starts(self) -> None:
        there = self.handheld(OLD)
        done = self.update(there)
        self.assertEqual((done["version"], done["installed_by"]), (NEW, "setup"))
        [(data, place)] = there.sent
        self.assertEqual(data, b"the new installer")
        self.assertRegex(place, rf"AllyCompanion\\Ally-Companion-Setup-{re.escape(NEW)}\.exe$")
        [begin] = there.began
        self.assertIn("C:\\Programs\\Ally Companion\\AllyCompanion.exe", begin)
        packed = re.search(r"b64decode\(''([\w+/=]+)''\)", begin)
        assert packed is not None
        script = base64.b64decode(packed[1]).decode()
        compile(script, "begin", "exec")
        for part in ("take_installer", hashlib.sha256(data).hexdigest(), NEW, json.dumps(place)):
            self.assertIn(part, script)

    def test_an_old_version_that_came_back_is_a_failure_with_its_reason(self) -> None:
        there = self.handheld(OLD)
        there.goes = {"ok": False, "message": f"Version {NEW} did not start properly, so version {OLD} was put back."}
        with self.assertRaisesRegex(SafetyViolationError, "did not start properly"):
            self.update(there)

    def test_what_the_handheld_refuses_is_shown(self) -> None:
        there = self.handheld(OLD)
        there.said = '{"ok": false, "error": "Ally Companion is open on the handheld."}'
        with self.assertRaisesRegex(SafetyViolationError, "is open on the handheld"):
            self.update(there)

    def test_a_changed_download_never_reaches_the_handheld(self) -> None:
        there = self.handheld(OLD)
        self.github.files[updates.INSTALLER_ASSET] = b"something else!!!"
        with self.assertRaisesRegex(SafetyViolationError, "not the file that was published"):
            self.update(there)
        self.assertEqual((there.sent, there.began), ([], []))

    def test_an_unpublished_version_is_not_sent(self) -> None:
        there = self.handheld(OLD)
        with self.assertRaisesRegex(SafetyViolationError, "is not published"):
            self.update(there, "99.0.0")
        self.assertEqual(there.sent, [])

    def test_the_same_version_does_nothing_and_a_newer_one_stays(self) -> None:
        there = self.handheld(NEW)
        self.assertTrue(self.update(there)["ok"])
        with self.assertRaisesRegex(SafetyViolationError, "Update Ally Companion on this computer first"):
            self.update(there, OLD)
        with self.assertRaisesRegex(SafetyViolationError, "cannot go back to version 0.0.1"):
            self.update(there, "0.0.1", allow_older=True)
        self.assertEqual((there.sent, there.began), ([], []))

    @mock.patch.object(provisioning, "_FIND_PROGRAM", provisioning._FIND_PROGRAM.replace("import winreg", "import no_list_here"))
    def test_the_real_scripts_find_the_installed_app(self) -> None:
        there = self.handheld(__version__)
        status = provisioning.inspect_handheld_local_app_status(there)
        self.assertEqual((status["installed"], status["installed_by"], status["installed_version"]), (True, "setup", __version__))
        self.assertTrue(status["up_to_date"], status)
        done = provisioning.deploy_local_app_to_handheld(there)
        self.assertEqual((done["installed_by"], there.sent), ("setup", []))

    @mock.patch.object(provisioning, "_FIND_PROGRAM", provisioning._FIND_PROGRAM.replace("import winreg", "import no_list_here"))
    def test_an_earlier_copy_beside_the_installed_app_stays_up_to_date_too(self) -> None:
        there = self.handheld(__version__)
        there.upload_file = functools.partial(_SimulatedHandheldTransport.upload_file, there)  # type: ignore[method-assign]
        copy = self.tmp / "appdata" / "AllyCompanion" / "app"
        (copy / "src" / "ally_companion").mkdir(parents=True)
        (copy / "launchers").mkdir()
        (copy / "launchers" / "Launch Ally Companion.cmd").write_text("rem", encoding="utf-8")
        (copy / "src" / "ally_companion" / "__main__.py").write_text("", encoding="utf-8")
        (copy / "src" / "ally_companion" / "__init__.py").write_text('__version__ = "0.0.1"\n', encoding="utf-8")
        before = provisioning.inspect_handheld_local_app_status(there)
        self.assertEqual((before["installed_version"], before["up_to_date"], before["update_available"]), (__version__, False, True))
        done = provisioning.deploy_local_app_to_handheld(there)
        self.assertEqual((done["installed_by"], done["version"]), ("setup", __version__))
        self.assertEqual(updates.version_in(copy / "src" / "ally_companion"), __version__)
        self.assertTrue(provisioning.inspect_handheld_local_app_status(there)["up_to_date"])


class OnTheHandheldTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / "app"
        (self.root / "_internal").mkdir(parents=True)
        (self.root / "AllyCompanion.exe").write_bytes(b"old")
        (self.root / "unins000.exe").write_bytes(b"")
        self.file = self.tmp / "sent.exe"
        self.file.write_bytes(b"new")
        self.sum = hashlib.sha256(b"new").hexdigest()
        self.install = updates.Install("windows_installer", self.root, updates.INSTALLER_ASSET)
        self.started: list[tuple[str, dict[str, Any]]] = []

        def start_helper(install: updates.Install, version: str, **more: Any) -> int:
            self.started.append((version, more))
            return 1

        for patcher in (
            mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.tmp / "cfg")}),
            mock.patch.object(update_helper, "find_install", lambda: self.install),
            mock.patch.object(update_helper, "start_helper", start_helper),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_the_file_is_laid_ready_and_the_helper_works_without_a_window(self) -> None:
        update_helper.take_installer(self.file, self.sum, NEW)
        self.assertEqual((self.install.work_dir / "new" / updates.INSTALLER_ASSET).read_bytes(), b"new")
        self.assertEqual(self.started, [(NEW, {"quiet": True, "start": update_helper._start_beside})])

    def test_a_damaged_file_changes_nothing(self) -> None:
        with self.assertRaisesRegex(updates.UpdateError, "did not reach the handheld complete"):
            update_helper.take_installer(self.file, "0" * 64, NEW)
        self.assertEqual((self.started, self.install.work_dir.exists()), ([], False))

    def test_not_while_the_app_is_open_there(self) -> None:
        with (
            mock.patch.object(update_helper, "_wait", lambda done, _s: done()),
            mock.patch.object(update_helper, "_programs_in", lambda _f: [7]),
            self.assertRaisesRegex(updates.UpdateError, "is open on the handheld"),
        ):
            update_helper.take_installer(self.file, self.sum, NEW)
        self.assertEqual(self.started, [])

    def test_a_quiet_helper_asks_the_new_version_and_opens_no_window(self) -> None:
        work = self.install.work_dir
        work.mkdir()
        opened: list[str] = []
        plan = {"old": OLD, "new": NEW, "kind": "windows_installer", "root": str(self.root), "quiet": True, "state": "ready"}
        (work / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
        helper = update_helper._Helper(work / "plan.json", lambda *_a: opened.append("window"))  # type: ignore[arg-type,return-value]
        (work / "previous").mkdir()
        with mock.patch.object(update_helper, "_answers", side_effect=[True, False]), mock.patch.object(update_helper, "_set_run_once"):
            self.assertTrue(helper.works(1))
            self.assertFalse(helper.works(1))
            helper.went_well()
            self.assertFalse((work / "previous").exists())
            helper.finish(ok=False, message="It did not work.")
        self.assertEqual(opened, [])
        self.assertEqual(updates.read_json(updates._result_path())["message"], "It did not work.")

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_windows_itself_starts_the_helper(self) -> None:
        mark = self.tmp / "it's here.txt"
        code = "import pathlib, sys; pathlib.Path(sys.argv[1]).write_text('yes')"
        self.assertGreater(update_helper._start_beside([sys.executable, "-c", code, str(mark)], self.tmp), 0)
        self.assertTrue(update_helper._wait(mark.is_file, 20))


class GoingBackTests(unittest.TestCase):
    def test_a_handheld_without_python_keeps_older_versions_off_the_list(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            from ally_companion.config import load_config, save_config

            save_config(load_config())
            self.assertEqual(updates.oldest_to_go_back_to(), updates.OLDEST_TO_GO_BACK_TO)
            updates.note_handheld_without_python()
            self.assertEqual(updates.oldest_to_go_back_to(), updates.FIRST_WITHOUT_PYTHON)
            save_config(load_config())  # the note has to outlive everything the app saves
            self.assertEqual(updates.oldest_to_go_back_to(), updates.FIRST_WITHOUT_PYTHON)


if __name__ == "__main__":
    unittest.main()
