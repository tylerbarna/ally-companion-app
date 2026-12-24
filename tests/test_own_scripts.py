"""The scripts for Windows exist once, and every kind of copy of the app finds them."""

from __future__ import annotations

import importlib.metadata
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from ally_companion.own_scripts import script_file
from ally_companion.safety import SafetyViolationError

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ("setup/Setup-Handheld-Remote.ps1", "setup/Connect-This-Handheld.ps1", "launchers/Launch Ally Companion.cmd",
           "launchers/install_windows_shortcut.ps1")


class OwnScriptsTests(unittest.TestCase):
    def test_a_folder_that_was_given_comes_first_and_a_missing_file_is_said(self) -> None:
        self.assertEqual(script_file(SCRIPTS[0]), ROOT / SCRIPTS[0])
        with tempfile.TemporaryDirectory() as tmp:
            mine = Path(tmp) / SCRIPTS[0]
            mine.parent.mkdir()
            mine.write_text("mine", encoding="utf-8")
            self.assertEqual(script_file(SCRIPTS[0], Path(tmp)), mine)
        with self.assertRaisesRegex(SafetyViolationError, "Install Ally Companion again"):
            script_file("setup/no-such-file.ps1")

    def test_the_python_package_has_every_part_of_the_app_and_the_same_scripts(self) -> None:
        try:
            found = importlib.metadata.version("setuptools")
        except importlib.metadata.PackageNotFoundError:
            found = "0"
        if int(found.split(".")[0]) < 77:
            self.skipTest("setuptools 77 or newer, which pyproject.toml asks for, is not here")
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "repo"
            leave_out = shutil.ignore_patterns(".git", "node_modules", "mobile", "tests", "dist", "build", "*.egg-info", "__pycache__")
            shutil.copytree(ROOT, copy, ignore=leave_out)
            # In a process of its own and with -I, or the folder "packaging" here hides the library of that name.
            build = "import sys; from setuptools import build_meta; print(build_meta.build_wheel(sys.argv[1]))"
            made = subprocess.run(
                [sys.executable, "-I", "-c", build, tmp], cwd=copy, capture_output=True, text=True, timeout=120, check=False
            )
            self.assertEqual(made.returncode, 0, made.stderr[-800:])
            wheel = made.stdout.split()[-1]
            with zipfile.ZipFile(Path(tmp) / wheel) as zf:
                zf.extractall(Path(tmp) / "site")
            site = Path(tmp) / "site"
            parts = {p.relative_to(ROOT / "src") for p in (ROOT / "src" / "ally_companion").rglob("*.py")}
            self.assertEqual(parts - {p.relative_to(site) for p in site.rglob("*.py")}, set())
            ask = "import sys; from ally_companion.provisioning import build_clean_handheld_app_zip_bytes as b; sys.stdout.buffer.write(b())"
            done = subprocess.run(
                [sys.executable, "-c", ask], cwd=tmp, env={**os.environ, "PYTHONPATH": str(site)}, capture_output=True, timeout=60, check=False,
            )
            self.assertEqual(done.returncode, 0, done.stderr[-800:])
            with zipfile.ZipFile(io.BytesIO(done.stdout)) as zf:
                self.assertFalse([n for n in zf.namelist() if "shipped" in n])
                for name in SCRIPTS:
                    self.assertEqual((site / "ally_companion" / "shipped" / name).read_bytes(), (ROOT / name).read_bytes())
                    if name in zf.namelist():
                        self.assertEqual(zf.read(name).splitlines(), (ROOT / name).read_bytes().removeprefix(b"\xef\xbb\xbf").splitlines())
                self.assertIn(SCRIPTS[0], zf.namelist())


if __name__ == "__main__":
    unittest.main()
