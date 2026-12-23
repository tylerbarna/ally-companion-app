"""The version number is the same everywhere, because Get Updates decides by comparing it."""

from __future__ import annotations

import importlib.util
import re
import shutil
import tempfile
import unittest
from pathlib import Path

import ally_companion
from ally_companion import updates

REPO_ROOT = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("app_version", REPO_ROOT / "packaging" / "app_version.py")
assert _spec is not None and _spec.loader is not None
app_version = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(app_version)


class AppVersionTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.copy = Path(tmp.name)
        for name in (app_version.APP_FILE, *app_version._COPIES):
            (self.copy / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(REPO_ROOT / name, self.copy / name)

    def test_every_part_of_the_app_has_the_same_version(self) -> None:
        self.assertEqual(app_version.app_version(), ally_companion.__version__)
        self.assertEqual(app_version.problems(), [])
        self.assertIsNotNone(updates.version_key(ally_companion.__version__))

    def test_the_change_list_describes_the_version_that_comes_next(self) -> None:
        base = ally_companion.__version__.split(".dev")[0]
        newest = re.search(r"(?m)^## (\S+)", (REPO_ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
        assert newest is not None
        self.assertEqual(newest[1], base)

    def test_setting_a_version_changes_every_copy_and_nothing_else(self) -> None:
        before = {n: (self.copy / n).read_text(encoding="utf-8").splitlines() for n in app_version._COPIES}
        app_version.set_version("7.8.9.dev2", self.copy)
        self.assertEqual(app_version.app_version(self.copy), "7.8.9.dev2")
        self.assertEqual(app_version.problems(root=self.copy), [])
        for name, old in before.items():
            new = (self.copy / name).read_text(encoding="utf-8").splitlines()
            changed = [line for was, line in zip(old, new, strict=True) if was != line]
            self.assertEqual(len(changed), len(app_version._COPIES[name]), name)
            self.assertTrue(all("7.8.9-dev.2" in line for line in changed), name)

    def test_one_forgotten_copy_is_noticed(self) -> None:
        app_version.set_version("7.8.9", self.copy)
        for name in app_version._COPIES:
            with self.subTest(name):
                path = self.copy / name
                good = path.read_text(encoding="utf-8")
                path.write_text(good.replace("7.8.9", "7.8.8", 1), encoding="utf-8")
                self.assertEqual(len(app_version.problems(root=self.copy)), 1)
                path.write_text(good, encoding="utf-8")

    def test_a_release_tag_must_name_exactly_this_version(self) -> None:
        app_version.set_version("1.2.3", self.copy)
        self.assertEqual(app_version.problems("v1.2.3", self.copy), [])
        for tag in ("v1.2.4", "1.2.3", "v1.2.3.dev1", "v1.2.30"):
            with self.subTest(tag):
                self.assertEqual(len(app_version.problems(tag, self.copy)), 1)
        app_version.set_version("1.2.3.dev1", self.copy)
        self.assertIn("test version", app_version.problems("v1.2.3.dev1", self.copy)[0])

    def test_a_number_the_app_could_not_compare_is_refused(self) -> None:
        for version in ("1.2", "v1.2.3", "1.2.3-beta", "1.2.3.dev", ""):
            with self.subTest(version), self.assertRaises(SystemExit):
                app_version.set_version(version, self.copy)
        self.assertEqual(app_version.app_version(self.copy), ally_companion.__version__)

    def test_the_package_and_the_installer_take_the_number_from_the_app(self) -> None:
        pyproject = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('version = { attr = "ally_companion.__version__" }', pyproject)
        self.assertNotRegex(pyproject, r'(?m)^version = "')
        installer = (REPO_ROOT / "packaging" / "windows_installer.iss").read_text(encoding="utf-8")
        self.assertIn("AppVersion={#MyAppVersion}", installer)
        self.assertNotIn("#define MyAppVersion", installer)
        workflow = (REPO_ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn('"/DMyAppVersion=$version"', workflow)
        self.assertIn('packaging/app_version.py check "$GITHUB_REF_NAME"', workflow)
        phone = (REPO_ROOT / "mobile" / "app.config.ts").read_text(encoding="utf-8")
        self.assertIn("version: version.split('-')[0]", phone)


if __name__ == "__main__":
    unittest.main()
