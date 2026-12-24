"""Going back to an earlier version: only a real one, checked like an update, and without losing newer settings."""

from __future__ import annotations

import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion import provisioning, update_helper, updates
from ally_companion.config import CompanionConfig, load_config, save_config
from ally_companion.safety import SafetyViolationError
from ally_companion.updates import Install, UpdateError
from tests import test_update_on_handheld as on_handheld
from tests import test_updates as base

NOW = "99.3.0"  # the version in use here, whatever the real one is
OLDEST = updates.OLDEST_TO_GO_BACK_TO
LIST = f"/repos/{updates.REPO}/releases?per_page=50"
NEWER_DATA = {"auto_backup": {"games": ["Überspiel", "雪"], "every": 1.50}, "playtime": [True, None, 12345678901234567890], "": ""}


def _entry(version: str, *files: str, size: int = 7, **extra: Any) -> dict[str, Any]:
    names = files or (updates.SOURCE_ASSET, updates.CHECKSUM_ASSET)
    return {
        "tag_name": f"v{version}", "published_at": "2026-12-20T08:00:00Z",
        "body": f"- News of {version}.\n{updates.END_OF_NEWS}\nTechnical part.",
        "assets": [{"name": n, "size": size} for n in names], **extra,
    }


class _Releases(base._GitHub):
    """Has the list of all releases too. The files are those of ``tag``."""

    def __init__(self) -> None:
        super().__init__()
        self.list: Any = []

    def offer(self, version: str, files: dict[str, bytes]) -> None:
        self.tag = f"v{version}"
        self.publish(updates.SOURCE_ASSET, base._zip({base.ZIP_PREFIX + k: v for k, v in files.items()}))
        self.list = [_entry(version, size=len(self.files[updates.SOURCE_ASSET]))]

    def _serve(self, to: BaseHTTPRequestHandler) -> None:
        if to.path != LIST:
            super()._serve(to)
            return
        data = json.dumps(self.list).encode()
        to.send_response(self.answer)
        to.send_header("Content-Length", str(len(data)))
        to.end_headers()
        to.wfile.write(data)


class _GoBackCase(base._UpdateCase):
    github: _Releases

    def setUp(self) -> None:
        with mock.patch.object(base, "_GitHub", _Releases):
            super().setUp()
        self.run_as(NOW)
        self.config = self.settings / "config.json"

    def run_as(self, version: str) -> None:
        for module in (updates, update_helper):
            patcher = mock.patch.object(module, "__version__", version)
            patcher.start()
            self.addCleanup(patcher.stop)

    def installed(self, *, broken: bool = False) -> Install:
        """The app as someone has it, and a published earlier version."""
        root = self.tmp / "Ally Companion folder"
        base._write(root, base._app_files(NOW))
        self.github.offer(OLDEST, base._app_files(OLDEST, broken=broken))
        return updates.find_install(root / "src" / "ally_companion")

    def copies(self) -> list[str]:
        return sorted(p.name for p in self.settings.glob("config-before-going-back-*"))


class ListTests(_GoBackCase):
    def setUp(self) -> None:
        super().setUp()
        self.here = Install("folder", self.tmp, updates.SOURCE_ASSET)

    def listed(self) -> list[str]:
        return [v["version"] for v in updates.earlier_versions(self.here)]

    def test_older_versions_with_date_and_news_and_the_newest_first(self) -> None:
        self.github.list = [_entry(v) for v in ("1.9.0", OLDEST, "99.2.9", "1.10.0")]
        self.assertEqual(self.listed(), ["99.2.9", "1.10.0", "1.9.0", OLDEST])
        self.assertEqual(
            updates.earlier_versions(self.here)[0],
            {"version": "99.2.9", "date": "2026-12-20", "news": "- News of 99.2.9.", "size": 7},
        )

    def test_nothing_that_is_not_an_earlier_finished_version(self) -> None:
        good = _entry("99.1.0")
        for what, other in {
            "draft": _entry("99.2.0", draft=True),
            "prerelease": _entry("99.2.0", prerelease=True),
            "the version in use": _entry(NOW),
            "newer": _entry("99.4.0"),
            "too old": _entry("1.1.3"),
            "much too old": _entry("0.9.9"),
            "test version": _entry("99.2.0.dev1"),
            **{f"odd version {tag!r}": _entry("1", tag_name=tag) for tag in (
                "nightly", "", "99.2.0", "v99.2", "v99.2.0-rc1", "v99.2.0\n", "v99.2.0/../../x", "v٩٩.2.0", None)},
        }.items():
            with self.subTest(what):
                self.github.list = [other, good]
                self.assertEqual(self.listed(), ["99.1.0"])

    def test_1_1_4_is_the_first_version_that_keeps_newer_settings(self) -> None:
        self.assertEqual(OLDEST, "1.1.4")

    def test_nothing_without_the_files_this_computer_needs(self) -> None:
        sums, app = updates.CHECKSUM_ASSET, updates.SOURCE_ASSET
        for what, entry in {
            "no files": _entry("99.2.0", assets=[]),
            "only for other computers": _entry("99.2.0", updates.MAC_ASSET, sums),
            "no checksums": _entry("99.2.0", app),
            "empty": _entry("99.2.0", size=0),
            "far too large": _entry("99.2.0", size=updates._MAX_DOWNLOAD_BYTES + 1),
        }.items():
            with self.subTest(what):
                self.github.list = [entry]
                self.assertEqual(self.listed(), [])
        self.github.list = [_entry("99.2.0", updates.MAC_ASSET, sums)]
        self.here = Install("mac_app", self.tmp, updates.MAC_ASSET)
        self.assertEqual(self.listed(), ["99.2.0"])

    def test_from_the_real_github_only_versions_with_a_proof_of_where_they_were_built(self) -> None:
        proven = _entry("99.1.0", updates.SOURCE_ASSET, updates.CHECKSUM_ASSET, updates.PROOF_ASSET)
        with (
            mock.patch.object(updates, "_test_server", return_value=""),
            mock.patch.object(updates, "_ask_github", return_value=[_entry("99.2.0"), proven]),
        ):
            self.assertEqual(self.listed(), ["99.1.0"])

    def test_github_is_asked_the_same_way_as_for_the_newest_version(self) -> None:
        updates.earlier_versions(self.here)
        updates.newest_release()
        (path, headers), (_latest, same) = self.github.seen
        self.assertEqual((path, headers), (LIST, same))

    def test_problems_are_said_in_plain_words(self) -> None:
        self.github.list = {"message": "odd"}
        with self.assertRaisesRegex(UpdateError, "could not be read"):
            self.listed()
        self.github.answer = 500
        with self.assertRaisesRegex(UpdateError, "could not answer right now"):
            self.listed()
        self.github.answer = 404
        self.assertEqual(self.listed(), [])


class PreparingTests(_GoBackCase):
    def _refused(self, install: Install, words: str, version: str = OLDEST) -> None:
        before = base._tree(install.root)
        with self.assertRaisesRegex(UpdateError, words):
            updates.prepare_earlier(install, version)
        self.assertEqual(base._tree(install.root), before, "the version in use was touched")
        self.assertFalse(install.work_dir.exists(), "something was left behind")

    def test_it_is_laid_ready_without_touching_the_one_in_use(self) -> None:
        install = self.installed()
        before = base._tree(install.root)
        ready = updates.prepare_earlier(install, OLDEST)
        self.assertEqual(ready, {"version": OLDEST, "work_dir": str(install.work_dir)})
        self.assertEqual({k: v for k, v in base._tree(install.root).items() if not k.startswith(".ally")}, before)
        self.assertEqual(updates.version_in(install.work_dir / "new" / "src" / "ally_companion"), OLDEST)

    def test_only_a_version_from_the_list_and_nothing_else_is_downloaded(self) -> None:
        install = self.installed()
        self.github.list += [_entry("1.1.3"), _entry(NOW), _entry("99.4.0"), _entry("99.2.0", draft=True)]
        for name in ("1.1.3", NOW, "99.4.0", "99.2.0", "50.0.0", "", f"v{OLDEST}", f"{OLDEST} ", f"../{OLDEST}",
                     f"{self.github.url}/{updates.REPO}/releases/download/v{OLDEST}/{updates.SOURCE_ASSET}", str(self.config)):
            with self.subTest(name):
                self._refused(install, "cannot go back to that version", name)
        self.assertEqual({path for path, _ in self.github.seen}, {LIST})

    def test_an_update_still_takes_nothing_older(self) -> None:
        install = self.installed()
        for accepted in ("", OLDEST):
            with self.assertRaisesRegex(UpdateError, "already have the newest"):
                updates.prepare(install, accepted_version=accepted)

    def test_a_wrong_checksum_and_a_wrong_version_inside(self) -> None:
        install = self.installed()
        self.github.sums[updates.SOURCE_ASSET] = "0" * 64
        self._refused(install, "damaged or is not the file")
        del self.github.sums[updates.SOURCE_ASSET]
        self._refused(install, "no way to check")
        self.github.offer(OLDEST, base._app_files("1.1.3"))
        self._refused(install, "not the version it should be")

    def test_a_cut_download_changes_nothing_and_trying_again_works(self) -> None:
        install = self.installed()
        for cut in (0, 10, len(self.github.files[updates.SOURCE_ASSET]) - 1):
            self.github.cut_after = cut
            self._refused(install, "connection was lost|did not arrive complete")
        self.github.cut_after = None
        self.assertEqual(updates.prepare_earlier(install, OLDEST)["version"], OLDEST)

    def test_a_copy_that_cannot_change_itself_says_so_before_asking_anyone(self) -> None:
        with self.assertRaisesRegex(UpdateError, "the reason"):
            updates.prepare_earlier(Install("folder", self.tmp, updates.SOURCE_ASSET, "the reason"), OLDEST)
        self.assertEqual(self.github.seen, [])


class SettingsCopyTests(_GoBackCase):
    def test_it_is_the_same_file_with_a_date_and_only_for_its_owner(self) -> None:
        self.assertIsNone(updates.keep_settings_copy(), "nothing to copy")
        self.config.write_bytes(b'{"odd":   1}\r\n')
        self.config.chmod(0o644)
        copy = updates.keep_settings_copy()
        assert copy is not None
        self.assertRegex(copy.name, r"^config-before-going-back-\d{4}-\d\d-\d\d_\d\d-\d\d-\d\d\.json$")
        self.assertEqual((copy.parent, copy.read_bytes()), (self.settings, self.config.read_bytes()))
        if os.name != "nt":
            self.assertEqual(copy.stat().st_mode & 0o777, 0o600)
        self.assertFalse(provisioning._should_bundle_relative_file(Path(copy.name)), "it may hold a key")

    def test_the_newest_five_stay_and_no_other_file_is_touched(self) -> None:
        self.config.write_text("{}", encoding="utf-8")
        mine = {f"config-before-going-back-2025-01-0{day}_10-00-00.json": b"x" for day in range(1, 8)}
        others = {name: b"other" for name in (
            "updates.json", "config.json.before-going-back", "config.json.corrupt-20250101_100000",
            "config-before-going-back-notes.json", "config-before-going-back-2025-01-01_10-00-00.json.bak",
            "my config-before-going-back-2025-01-01_10-00-00.json",
            "config-before-going-back-2024-01-01_10-00-00.json/inside.txt",
        )}
        base._write(self.settings, {**mine, **others})
        copy = updates.keep_settings_copy()
        assert copy is not None
        kept = {p.relative_to(self.settings).as_posix() for p in self.settings.rglob("*") if p.is_file()}
        self.assertEqual(kept, {"config.json", copy.name, *others, *sorted(mine)[-4:]})

    def test_several_in_one_second_and_a_clock_that_was_set_back(self) -> None:
        for _ in range(3):
            with mock.patch.object(updates.time, "strftime", return_value="2026-12-23_08-00-00"):
                self.config.write_text("{}", encoding="utf-8")
                updates.keep_settings_copy()
        self.assertEqual(len(self.copies()), 3)
        base._write(self.settings, {f"config-before-going-back-2999-01-0{day}_10-00-00.json": b"x" for day in range(1, 8)})
        copy = updates.keep_settings_copy()
        assert copy is not None
        self.assertTrue(copy.is_file())
        self.assertEqual(len(self.copies()), updates.SETTINGS_COPIES)


class DailyOfferTests(_GoBackCase):
    def setUp(self) -> None:
        super().setUp()
        save_config(CompanionConfig(host="handheld.test"))
        self.run_as(OLDEST)

    def offered(self, newest: str) -> tuple[bool, str]:
        self.github.tag = f"v{newest}"
        updates.check_now()
        now = updates.status(Install("folder", self.tmp, updates.SOURCE_ASSET))
        return now["available"], now["left_version"]

    def test_the_version_that_was_left_is_not_offered_but_a_newer_one_is(self) -> None:
        self.assertEqual(self.offered(NOW), (True, ""))
        updates.remember_left_version(NOW, OLDEST)
        self.assertEqual(self.offered(NOW), (False, NOW))
        self.assertEqual(self.offered("99.3.1"), (True, NOW))

    def test_the_person_can_still_install_the_version_they_left(self) -> None:
        install = self.installed()
        updates.remember_left_version(NOW, OLDEST)
        self.github.offer(NOW, base._app_files(NOW))
        self.assertEqual(updates.prepare(install, accepted_version=NOW)["version"], NOW)

    def test_going_back_twice_remembers_the_newest_one_that_was_left(self) -> None:
        updates.remember_left_version(NOW, "1.2.0")
        updates.remember_left_version("1.2.0", OLDEST)
        self.assertEqual(self.offered(NOW), (False, NOW))

    def test_it_stays_when_an_open_app_saves_and_goes_with_an_update(self) -> None:
        open_app = load_config()
        updates.remember_left_version(NOW, OLDEST)
        open_app.port = 2201
        save_config(open_app)
        self.assertEqual(self.offered(NOW), (False, NOW))
        updates.remember_left_version(OLDEST, "99.3.1")
        self.assertNotIn(updates.LEFT_VERSION_KEY, json.loads(self.config.read_text(encoding="utf-8")))
        self.assertEqual(self.offered(NOW), (True, ""))

    def test_missing_and_damaged_settings_are_left_alone(self) -> None:
        for data in (b"", b"[]", b'{"host": '):
            self.config.write_bytes(data)
            updates.remember_left_version(NOW, OLDEST)
            self.assertEqual(self.config.read_bytes(), data)
            self.assertEqual(self.offered(NOW), (True, ""))
        self.config.unlink()
        updates.remember_left_version(NOW, OLDEST)
        self.assertFalse(self.config.exists())


# What a version does that knows nothing about going back: it starts, shows its page and saves a setting.
_OPEN = """
from ally_companion import update_helper as h
from ally_companion.config import load_config, save_config
import time
{first}
h.note_starting(); h.confirm_started()
cfg = load_config(); cfg.port = {port}; save_config(cfg)
time.sleep(60)
"""
_KNOWS_NOTHING = "h.remember_left_version = lambda *_a: None"


class WholeWayTests(_GoBackCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.object(update_helper, "_set_run_once")  # Windows' real list is not for tests
        patcher.start()
        self.addCleanup(patcher.stop)
        self.opened: list[str] = []
        self.running: list[subprocess.Popen[bytes]] = []
        save_config(CompanionConfig(host="handheld.test"))
        self.config.write_text(json.dumps({**self.stored(), **NEWER_DATA}, indent=2) + "\n", encoding="utf-8")

    def stored(self) -> dict[str, Any]:
        return json.loads(self.config.read_text(encoding="utf-8"))

    def opener(self, port: int, first: str = "") -> Callable[[str, Path], subprocess.Popen[bytes]]:
        def start(_kind: str, root: Path) -> subprocess.Popen[bytes]:
            self.opened.append(updates.version_in(root / "src" / "ally_companion"))
            env = {**update_helper._clean_env(), "PYTHONPATH": str(root / "src")}
            code = _OPEN.format(port=port, first=first)
            proc = subprocess.Popen([sys.executable, "-c", code], cwd=root, env=env, stderr=subprocess.DEVNULL)
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
            self.running.append(proc)
            return proc

        return start

    def replace(self, install: Install, old: str, new: str, opener: Callable[[str, Path], subprocess.Popen[bytes]]) -> int:
        """Do what the helper does after the app has closed."""
        plan = install.work_dir / "plan.json"
        plan.write_text(json.dumps({
            "kind": install.kind, "root": str(install.root), "old": old, "new": new,
            "app_pid": 0, "helper_pid": 0, "state": "ready", "at": time.time(),
        }), encoding="utf-8")
        return update_helper.finish_update(plan, open_it=opener, start_seconds=60)

    def close(self, install: Install, port: int) -> None:
        self.assertTrue(base._wait_for_real(lambda: self.stored()["port"] == port, 20), "the opened version did not save")
        for proc in self.running:
            proc.kill()
            proc.wait()
        shutil.rmtree(install.work_dir)

    def assert_newer_data_is_the_same(self) -> None:
        as_written = json.dumps(NEWER_DATA, indent=2)[1:-2]
        self.assertIn(as_written, self.config.read_text(encoding="utf-8"))

    def test_back_and_forth_keeps_every_byte_that_the_newer_version_stored(self) -> None:
        install = self.installed()
        before = self.config.read_bytes()
        self.assert_newer_data_is_the_same()
        updates.prepare_earlier(install, OLDEST)
        self.assertEqual(self.copies(), [], "it is made when the app has closed")
        self.assertEqual(self.replace(install, NOW, OLDEST, self.opener(2201, _KNOWS_NOTHING)), 0)
        self.close(install, 2201)
        self.assertEqual(self.opened, [OLDEST])
        self.assertEqual(updates.version_in(install.root / "src" / "ally_companion"), OLDEST)
        self.assert_newer_data_is_the_same()
        self.assertEqual(self.stored()[updates.LEFT_VERSION_KEY], NOW)
        self.assertEqual([(self.settings / name).read_bytes() for name in self.copies()], [before])
        self.assertIn(f"went back from {NOW} to {OLDEST}", updates.status(install)["last_result"]["message"])

        self.run_as(OLDEST)
        self.github.offer(NOW, base._app_files(NOW))
        updates.prepare(install)
        with mock.patch.object(update_helper, "remember_left_version"):  # the helper of an older version has no such thing
            self.assertEqual(self.replace(install, OLDEST, NOW, self.opener(2202)), 0)
        self.close(install, 2202)
        self.assertEqual(self.opened, [OLDEST, NOW])
        self.assert_newer_data_is_the_same()
        self.assertNotIn(updates.LEFT_VERSION_KEY, self.stored())
        self.assertEqual(self.stored(), {**json.loads(before), "port": 2202})
        self.assertEqual(len(self.copies()), 1, "an update makes no copy")
        self.assertIn("was updated", updates.status(install)["last_result"]["message"])

    def test_an_earlier_version_that_does_not_start_is_taken_back(self) -> None:
        install = self.installed(broken=True)
        files, settings = base._tree(install.root), self.config.read_bytes()
        updates.prepare_earlier(install, OLDEST)
        self.assertEqual(self.replace(install, NOW, OLDEST, self.opener(2201)), 1)
        self.assertEqual(self.opened, [OLDEST, NOW])
        for proc in self.running:
            proc.kill()
            proc.wait()
        self.assertEqual({k: v for k, v in base._tree(install.root).items() if not k.startswith(".ally")}, files)
        now = self.stored()
        self.assertEqual({**now, "port": 22}, json.loads(settings), "only the version that was opened again may have saved")
        self.assertNotIn(updates.LEFT_VERSION_KEY, now)

    def test_without_a_copy_of_the_settings_nothing_is_replaced(self) -> None:
        install = self.installed()
        files = base._tree(install.root)
        updates.prepare_earlier(install, OLDEST)
        with (
            mock.patch.object(updates, "write_bytes_atomic", side_effect=OSError(28, "No space left on device")),
            mock.patch.object(update_helper._Replacement, "put_new_in", side_effect=AssertionError("replaced")) as replaced,
        ):
            self.assertEqual(self.replace(install, NOW, OLDEST, self.opener(2201)), 1)
        replaced.assert_not_called()
        self.assertEqual(self.opened, [NOW])
        self.assertEqual({k: v for k, v in base._tree(install.root).items() if not k.startswith(".ally")}, files)


class OnTheHandheldTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.app = self.root / "AllyCompanion" / "app"
        self.handheld = on_handheld.Handheld()
        self.deploy("1.3.0")

    def deploy(self, version: str, **more: Any) -> None:
        package = self.root / f"pkg-{version}" / "ally_companion"
        base._write(package, {"__init__.py": f'__version__ = "{version}"\n'.encode(), "__main__.py": b"def main():\n    return 0\n"})
        provisioning.deploy_local_app_to_handheld(
            self.handheld, create_shortcuts=False, install_dir_override=str(self.app),
            config_dir_override=str(self.root / "cfg"), repo_or_pkg_root=package, **more,
        )

    def version(self) -> str:
        return str(json.loads((self.app / "installed_version.json").read_text(encoding="utf-8"))["version"])

    def test_an_older_version_only_when_asked_for(self) -> None:
        for more in ({}, {"allow_older": False}):
            with self.assertRaisesRegex(SafetyViolationError, "already has version 1.3.0, which is newer than version 1.2.0"):
                self.deploy("1.2.0", **more)
            self.assertEqual(self.version(), "1.3.0")
        argument = inspect.signature(provisioning.deploy_local_app_to_handheld).parameters["allow_older"]
        self.assertEqual((argument.kind, argument.default), (argument.KEYWORD_ONLY, False))
        cfg = self.root / "cfg" / "config.json"
        cfg.write_text(json.dumps({**json.loads(cfg.read_text(encoding="utf-8")), **NEWER_DATA}), encoding="utf-8")
        self.deploy("1.2.0", allow_older=True)
        self.assertEqual(self.version(), "1.2.0")
        kept = json.loads(cfg.read_text(encoding="utf-8"))
        self.assertEqual({key: kept.get(key, "GONE") for key in NEWER_DATA}, NEWER_DATA)

    def test_never_one_that_would_remove_newer_settings(self) -> None:
        with self.assertRaisesRegex(SafetyViolationError, "cannot go back to version 1.1.3.*would remove settings"):
            self.deploy("1.1.3", allow_older=True)
        self.assertEqual(self.version(), "1.3.0")
        self.deploy(OLDEST, allow_older=True)
        self.assertEqual(self.version(), OLDEST)


if __name__ == "__main__":
    unittest.main()
