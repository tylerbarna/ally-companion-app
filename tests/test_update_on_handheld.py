"""Update on Handheld: the old version stays until the new one is in place, whatever is open or was cut off there."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any

from ally_companion import provisioning
from ally_companion.device_lock import device_operation
from ally_companion.locks import OperationLockedError
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from tests.test_wave4b_sd_sync_provisioning import _SimulatedHandheldTransport


class Handheld(_SimulatedHandheldTransport):
    """Runs the real script. ``before`` is put in front of the part that replaces the app."""

    before = ""

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        if "stage_dir" in script:
            script = self.before + script
        return super().run_python(script, timeout)


class UpdateOnHandheldTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.app = self.root / "AllyCompanion" / "app"
        self.handheld = Handheld()
        self._deploy("1.0.0")

    def _deploy(self, version: str) -> dict[str, Any]:
        package = self.root / f"pkg-{version}" / "ally_companion"
        package.mkdir(parents=True, exist_ok=True)
        (package / "__init__.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
        (package / "__main__.py").write_text("def main():\n    return 0\n", encoding="utf-8")
        return provisioning.deploy_local_app_to_handheld(
            self.handheld, create_shortcuts=False, install_dir_override=str(self.app),
            config_dir_override=str(self.root / "cfg"), repo_or_pkg_root=package,
        )

    def _version(self) -> str:
        return str(json.loads((self.app / "installed_version.json").read_text(encoding="utf-8"))["version"])

    def _beside(self) -> list[str]:
        return sorted(p.name for p in self.app.parent.iterdir())

    def test_a_program_that_runs_in_the_folder(self) -> None:
        with subprocess.Popen([sys.executable, "-c", "input()"], cwd=self.app / "src", stdin=subprocess.PIPE) as busy:
            if os.name != "nt":  # only Windows holds on to the folder, so say no as Windows does
                self.handheld.before = (
                    "import os\n_real = os.replace\ndef _no(a, b):\n"
                    f"    if str(a) == {str(self.app)!r}: raise PermissionError(13, 'Access is denied')\n    _real(a, b)\nos.replace = _no\n"
                )
            with self.assertRaisesRegex(SafetyViolationError, "still open on the handheld"):
                self._deploy("1.1.0")
            self.assertEqual((self._version(), self._beside()), ("1.0.0", ["app"]))
            busy.communicate(b"\n", timeout=60)
        self.handheld.before = ""
        self._deploy("1.1.0")
        self.assertEqual((self._version(), self._beside()), ("1.1.0", ["app"]))

    def test_a_folder_that_is_held_for_a_moment(self) -> None:
        self.handheld.before = (
            "import os\n_real, _left = os.replace, [3]\ndef _soon(a, b):\n    if '._staging_' in os.path.basename(str(a)) and _left[0]:\n"
            "        _left[0] -= 1; raise PermissionError(13, 'Access is denied')\n    _real(a, b)\nos.replace = _soon\n"
        )
        self._deploy("1.1.0")
        self.assertEqual((self._version(), self._beside()), ("1.1.0", ["app"]))

    def test_what_a_cut_off_update_left_is_put_right(self) -> None:
        old, half = self.app.with_name("app._prev_41"), self.app.with_name("app._staging_41")
        half.mkdir()
        mine = self.app.with_name("app._prev_notes")
        mine.mkdir()
        self.app.rename(old)
        self.handheld.before = "import zipfile\ndef _broken(*a, **k): raise OSError('the drive is full')\nzipfile.ZipFile = _broken\n"
        with self.assertRaisesRegex(SafetyViolationError, "drive is full"):
            self._deploy("1.1.0")
        self.assertEqual(self._version(), "1.0.0", "the version from before the cut has to come back first")
        self.handheld.before = ""
        self._deploy("1.1.0")
        self.assertEqual((self._version(), self._beside()), ("1.1.0", ["app", mine.name]))

    def test_not_while_the_handheld_updates_itself(self) -> None:
        plan = self.app / ".ally-companion-update" / "plan.json"
        plan.parent.mkdir()
        plan.write_text(json.dumps({"state": "replacing", "at": time.time()}), encoding="utf-8")
        with self.assertRaisesRegex(SafetyViolationError, "updating itself"):
            self._deploy("1.1.0")
        self.assertEqual(self._version(), "1.0.0")
        plan.write_text(json.dumps({"state": "replacing", "at": time.time() - 7200}), encoding="utf-8")  # that one was cut off
        self._deploy("1.1.0")
        self.assertEqual(self._version(), "1.1.0")

    def test_not_beside_the_work_of_another_computer(self) -> None:
        with device_operation(self.handheld, "storage.move"), self.assertRaises(OperationLockedError):
            self._deploy("1.1.0")
        self.assertEqual(self._version(), "1.0.0")

    def test_the_phone_service_is_started_again_whatever_happens(self) -> None:
        said = self.root / "said.txt"
        for works in (True, False):
            said.write_text("", encoding="utf-8")
            self.handheld.before = (
                f"import subprocess, zipfile\nclass _R: stdout = 'stopped'\ndef _run(cmd, **k):\n    open({str(said)!r}, 'a').write(cmd[-1] + '\\n'); return _R\n"
                "subprocess.run = _run\n"
            )
            if not works:
                self.handheld.before += (
                    "import os\n_real = os.replace\ndef _no(a, b):\n    if '._staging_' in os.path.basename(str(a)): raise OSError('broken')\n    _real(a, b)\nos.replace = _no\n"
                )
            real, self.handheld.run_python = self.handheld.run_python, lambda script, timeout=30: real(  # type: ignore[method-assign]  # noqa: B023
                script.replace('on_windows = os.name == "nt"', "on_windows = True").replace("if os.name == \"nt\" and (not _ps", "if False and (not _ps"), timeout)
            try:
                if works:
                    self._deploy("1.1.0")
                else:
                    with self.assertRaisesRegex(SafetyViolationError, "broken"):
                        self._deploy("1.2.0")
            finally:
                del self.handheld.run_python
            orders = said.read_text(encoding="utf-8").splitlines()
            self.assertEqual(["Stop-ScheduledTask" in orders[0], "Start-ScheduledTask" in orders[1], len(orders)], [True, True, 2])
            self.assertIn(f"StartsWith('{self.app}{os.sep}'", orders[0])
            self.assertEqual(self._version(), "1.1.0")


if __name__ == "__main__":
    unittest.main()
