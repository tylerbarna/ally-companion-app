"""Regression tests for the data-safety audit: saves, mods, settings, sync, uploads, and media export."""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ally_companion import config as config_mod
from ally_companion import safety, sync
from ally_companion.api import transfers as api_transfers
from ally_companion.config import CompanionConfig, load_config, save_config
from ally_companion.device_lock import device_operation
from ally_companion.discovery.paths import DiscoveredEnvironment
from ally_companion.features import emudeck, media, saves
from ally_companion.features.mods import archive, discovery, engines
from ally_companion.jobs import JobCancelledError
from ally_companion.locks import OperationLockedError
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from tests.test_wave3_mods_ecosystem import _TempHandheldTransport

IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0


class _Handheld(_TempHandheldTransport):
    """Runs handheld scripts locally, with an optional prelude injected into scripts that contain a marker."""

    def __init__(self, *, prelude: str = "", marker: str = "", **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.prelude = prelude
        self.marker = marker

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        if self.prelude and self.marker in script:
            script = self.prelude + script
        return super().run_python(script, timeout=min(timeout, 120))


def _deny_removal(leaf: str) -> str:
    """Python source that makes one file behave as if another Windows program had it open."""
    return (
        "import os as _o\n"
        "def _deny(f):\n"
        "    def g(p, *a, **k):\n"
        f"        if str(p).endswith({leaf!r}): raise PermissionError(13, 'in use', str(p))\n"
        "        return f(p, *a, **k)\n"
        "    return g\n"
        "_o.unlink = _deny(_o.unlink); _o.remove = _deny(_o.remove)\n"
    )


def _fail_replace(condition: str) -> str:
    """Python source that makes ``os.replace(a, b)`` fail when ``condition`` holds."""
    return (
        "import os as _o\n_rp = _o.replace\n"
        "def _r(a, b, *k, **kw):\n"
        f"    if {condition}: raise OSError(28, 'No space left')\n"
        "    return _rp(a, b, *k, **kw)\n"
        "_o.replace = _r\n"
    )


def _zip(path: Path, files: dict[str, str]) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        for name, text in files.items():
            zf.writestr(name, text)
    return path


class _TempCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.backup = self.root / "AllyCompanion"
        self.profile = self.root / "User"
        self.profile.mkdir()
        self.emulation = self.root / "Emulation"
        self.env = {
            "USERPROFILE": str(self.profile),
            "HOME": str(self.profile),
            "ALLY_COMPANION_CONFIG_DIR": str(self.root / "remote_cfg"),
            "ALLY_COMPANION_DEVICE_LOCK_DIR": str(self.root / "lease"),
            "PATH": os.environ["PATH"] if os.name == "nt" else "/usr/bin:/bin",
        }
        discovered = DiscoveredEnvironment(
            username="Player",
            steam_path="",
            steam_libraries=[],
            xbox_roots=[],
            emulation_roots=[str(self.emulation)],
            volumes=[],
            backup_root=str(self.backup),
            user_profile=str(self.profile),
        )
        for mod in (saves, emudeck, engines):
            patcher = mock.patch.object(mod, "discover_environment", return_value=discovered)
            patcher.start()
            self.addCleanup(patcher.stop)

    def tx(self, **kwargs: Any) -> _Handheld:
        extra = kwargs.pop("extra_env", {})
        return _Handheld(extra_env={**self.env, **extra}, **kwargs)


@unittest.skipIf(os.name == "nt", "uses a POSIX stand-in for ludusavi.exe")
class TestLudusaviRestore(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.live = self.profile / "Saved Games" / "Hades" / "p.sav"
        self.live.parent.mkdir(parents=True)
        self.live.write_text("LIVE", encoding="utf-8")
        hades = self.backup / "Saves" / "Hades"
        hades.mkdir(parents=True)
        (hades / "mapping.yaml").write_text("name: Hades\n", encoding="utf-8")
        self.registry = self.root / "registry.txt"
        self.registry.write_text("CURRENT", encoding="utf-8")
        self.args_log = self.root / "args.txt"
        self.bin = self.root / "bin"
        self.bin.mkdir()

    def _install_fake(self, games: dict[str, Any]) -> _Handheld:
        exe = self.bin / "ludusavi"
        exe.write_text(
            f"#!{sys.executable}\n"
            "import json, pathlib, sys\n"
            f"games = json.loads({json.dumps(json.dumps(games))})\n"
            "if '--preview' in sys.argv:\n"
            "    print(json.dumps({'overall': {}, 'games': games})); sys.exit(0)\n"
            f"pathlib.Path({str(self.args_log)!r}).write_text(json.dumps(sys.argv[1:]))\n"
            "names = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else list(games)\n"
            "for n in names:\n"
            "    for f in games[n].get('files', {}): pathlib.Path(f).write_text('OLD!')\n"
            f"    if games[n].get('registry'): pathlib.Path({str(self.registry)!r}).write_text('OLD')\n"
            "print(json.dumps({'games': {n: {} for n in names}}))\n",
            encoding="utf-8",
        )
        exe.chmod(0o755)
        return self.tx(extra_env={"PATH": f"{self.bin}:/usr/bin:/bin"})

    def test_registry_game_is_skipped_and_only_planned_games_are_named(self) -> None:
        tx = self._install_fake({
            "Hades": {"decision": "Processed", "files": {str(self.live): {"bytes": 4}}},
            "RegGame": {"decision": "Processed", "files": {}, "registry": {"HKEY_CURRENT_USER/Software/RegGame": {}}},
        })
        prev = saves.preview_or_restore_save_snapshot(tx, snapshot_id="ludusavi_latest", dry_run=True)
        self.assertEqual([g["name"] for g in prev["skipped_games"]], ["RegGame"])
        self.assertTrue(any("RegGame" in w for w in prev["warnings"]))

        out = saves.preview_or_restore_save_snapshot(tx, snapshot_id="ludusavi_latest", dry_run=False)
        self.assertEqual(self.registry.read_text(encoding="utf-8"), "CURRENT")
        self.assertEqual(self.live.read_text(encoding="utf-8"), "OLD!")
        self.assertEqual([g["name"] for g in out["skipped_games"]], ["RegGame"])
        args = json.loads(self.args_log.read_text(encoding="utf-8"))
        self.assertEqual(args[args.index("--") + 1 :], ["Hades"])

    def test_restoring_one_game_leaves_the_others_alone(self) -> None:
        other = self.live.with_name("other.sav")
        other.write_text("LIVE", encoding="utf-8")
        tx = self._install_fake({
            "Hades": {"decision": "Processed", "files": {str(self.live): {"bytes": 4}}},
            "Other: Game": {"decision": "Processed", "files": {str(other): {"bytes": 4}}},
        })
        for wrong in ([], ["Not There"]):
            with self.assertRaises(SafetyViolationError):
                saves.preview_or_restore_save_snapshot(tx, snapshot_id="ludusavi_latest", dry_run=False, only_games=wrong)
        self.assertFalse(self.args_log.exists())
        saves.preview_or_restore_save_snapshot(tx, snapshot_id="ludusavi_latest", dry_run=False, only_games=["Other: Game"])
        self.assertEqual((self.live.read_text(encoding="utf-8"), other.read_text(encoding="utf-8")), ("LIVE", "OLD!"))
        args = json.loads(self.args_log.read_text(encoding="utf-8"))
        self.assertEqual(args[args.index("--") + 1 :], ["Other: Game"])

    def test_registry_file_in_backup_is_enough_to_skip_the_game(self) -> None:
        (self.backup / "Saves" / "Hades" / "registry.yaml").write_text("---\n", encoding="utf-8")
        tx = self._install_fake({"Hades": {"decision": "Processed", "files": {str(self.live): {"bytes": 4}}}})
        with self.assertRaisesRegex(SafetyViolationError, "registry"):
            saves.preview_or_restore_save_snapshot(tx, snapshot_id="ludusavi_latest", dry_run=False)
        self.assertEqual(self.live.read_text(encoding="utf-8"), "LIVE")
        self.assertFalse(self.args_log.exists())


class TestSaveBackupAndRestore(_TempCase):
    def _emu_saves(self) -> Path:
        folder = self.emulation / "saves" / "pcsx2"
        folder.mkdir(parents=True)
        (folder / "a.ps2").write_text("ok", encoding="utf-8")
        return folder

    @unittest.skipIf(os.name == "nt" or IS_ROOT, "needs enforced POSIX file permissions")
    def test_unreadable_save_makes_the_backup_partial(self) -> None:
        locked = self._emu_saves() / "locked.ps2"
        locked.write_text("important", encoding="utf-8")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o600)
        for out in (
            saves.run_save_backup(self.tx(), dry_run=False, force_native=True),
            emudeck.backup_emudeck_saves(self.tx(), dry_run=False),
        ):
            self.assertFalse(out["ok"])
            self.assertTrue(out["partial"])
            self.assertIn("locked.ps2", out["error"])
            self.assertEqual([Path(s["path"]).name for s in out["skipped_files"]], ["locked.ps2"])
        self.assertEqual(len(list((self.backup / "Saves").glob("EmuDeckSaves_*.zip"))), 2)

    def test_save_rewritten_during_the_copy_still_produces_a_restorable_archive(self) -> None:
        card = self._emu_saves() / "mc.ps2"
        card.write_text("v1", encoding="utf-8")
        # The emulator writes the card once, right after the backup opened it.
        prelude = (
            "import builtins as _b\n_open = _b.open\n_done = []\n"
            "def _o(p, mode='r', *a, **k):\n"
            "    fh = _open(p, mode, *a, **k)\n"
            f"    if str(p) == {str(card)!r} and mode == 'rb' and not _done:\n"
            "        _done.append(1)\n"
            "        with _open(p, 'w') as w: w.write('version2')\n"
            "    return fh\n"
            "_b.open = _o\n"
        )
        out = emudeck.backup_emudeck_saves(self.tx(prelude=prelude, marker="backup_emudeck_zip"), dry_run=False)
        self.assertTrue(out["ok"], out)
        card.write_text("later", encoding="utf-8")
        saves.preview_or_restore_save_snapshot(self.tx(), snapshot_id=out["archive_name"], dry_run=False)
        self.assertEqual(card.read_text(encoding="utf-8"), "version2")
        self.assertEqual(list((self.backup / "Saves").glob("*.part")), [])

    def test_failed_archive_leaves_no_file_that_looks_like_a_backup(self) -> None:
        self._emu_saves()
        prelude = (
            "import zipfile as _z\n"
            "def _fail(self, *a, **k): raise OSError(28, 'No space left on device')\n"
            "_z.ZipFile.writestr = _fail\n"
        )
        out = emudeck.backup_emudeck_saves(self.tx(prelude=prelude, marker="backup_emudeck_zip"), dry_run=False)
        self.assertFalse(out["ok"])
        self.assertIn("No space left", out["error"])
        self.assertEqual(list((self.backup / "Saves").iterdir()), [])

    def test_low_disk_space_is_refused_before_writing(self) -> None:
        self._emu_saves()
        prelude = (
            "import shutil as _s, collections as _c\n"
            "_s.disk_usage = lambda p: _c.namedtuple('U', 'total used free')(10, 9, 1)\n"
        )
        out = emudeck.backup_emudeck_saves(self.tx(prelude=prelude, marker="backup_emudeck_zip"), dry_run=False)
        self.assertFalse(out["ok"])
        self.assertIn("Not enough free space", out["error"])

    def test_nothing_to_back_up_is_not_success(self) -> None:
        for out in (
            saves.run_save_backup(self.tx(), dry_run=False, force_native=True),
            emudeck.backup_emudeck_saves(self.tx(), dry_run=False),
        ):
            self.assertFalse(out["ok"])
            self.assertTrue(out["nothing_to_back_up"])

    def test_running_emulator_is_reported_with_the_backup(self) -> None:
        self._emu_saves()
        out = saves.run_save_backup(self.tx(ps_stdout="explorer,pcsx2-qtx64-avx2"), dry_run=False, force_native=True)
        self.assertTrue(out["ok"])
        self.assertTrue(any("pcsx2-qtx64-avx2" in w for w in out["warnings"]))

    def _native_snapshot(self) -> tuple[Path, str]:
        folder = self.profile / "Saved Games" / "G"
        folder.mkdir(parents=True)
        (folder / "a.sav").write_text("old", encoding="utf-8")
        out = saves.run_save_backup(self.tx(), dry_run=False, force_native=True)
        self.assertTrue(out["ok"], out)
        return folder, out["snapshot_id"]

    def test_restore_is_blocked_by_more_emulators_and_store_games(self) -> None:
        folder, snap = self._native_snapshot()
        for procs in (
            "explorer,xenia_canary",
            "explorer,citron",
            "explorer,sudachi",
            "explorer,suyu",
            "explorer,shadPS4",
            "explorer,pcsx2-qtx64-avx2",
            "explorer,SomeGame-Win64-Shipping",
            "explorer,eldenring\ngame:eldenring",
        ):
            with self.subTest(procs=procs), self.assertRaisesRegex(SafetyViolationError, "running"):
                saves.preview_or_restore_save_snapshot(self.tx(ps_stdout=procs), snapshot_id=snap, dry_run=False)
        with self.assertRaisesRegex(SafetyViolationError, "Could not check which games are running"):
            saves.preview_or_restore_save_snapshot(self.tx(ps_stdout=""), snapshot_id=snap, dry_run=False)
        self.assertEqual((folder / "a.sav").read_text(encoding="utf-8"), "old")

    @unittest.skipIf(os.name == "nt", "uses a POSIX stand-in for powershell.exe")
    def test_game_started_after_the_first_check_stops_the_restore(self) -> None:
        folder, snap = self._native_snapshot()
        (folder / "a.sav").write_text("current", encoding="utf-8")
        fake_bin = self.root / "bin"
        fake_bin.mkdir()
        shim = fake_bin / "powershell.exe"
        env = {"PATH": f"{fake_bin}:/usr/bin:/bin"}
        for body, message in (("echo explorer,RetroArch", "retroarch"), ("exit 1", "Could not check")):
            shim.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            shim.chmod(0o755)
            with self.subTest(body=body), self.assertRaisesRegex(SafetyViolationError, message):
                saves.preview_or_restore_save_snapshot(self.tx(extra_env=env), snapshot_id=snap, dry_run=False)
            self.assertEqual({p.name: p.read_text(encoding="utf-8") for p in folder.iterdir()}, {"a.sav": "current"})
        shim.write_text("#!/bin/sh\necho explorer\n", encoding="utf-8")
        saves.preview_or_restore_save_snapshot(self.tx(extra_env=env), snapshot_id=snap, dry_run=False)
        self.assertEqual((folder / "a.sav").read_text(encoding="utf-8"), "old")

    def test_undoing_a_restore_removes_only_the_files_it_added(self) -> None:
        folder, snap = self._native_snapshot()
        (folder / "a.sav").unlink()
        (folder / "b.sav").write_text("newer", encoding="utf-8")
        first = saves.preview_or_restore_save_snapshot(self.tx(), snapshot_id=snap, dry_run=False)
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["a.sav", "b.sav"])
        undo_id = first["pre_restore_snapshot_id"]
        prev = saves.preview_or_restore_save_snapshot(self.tx(), snapshot_id=undo_id, dry_run=True)
        self.assertEqual([Path(p).name for p in prev["files_to_remove"]], ["a.sav"])
        saves.preview_or_restore_save_snapshot(self.tx(), snapshot_id=undo_id, dry_run=False)
        self.assertEqual([p.name for p in folder.iterdir()], ["b.sav"])

        again = saves.preview_or_restore_save_snapshot(self.tx(), snapshot_id=snap, dry_run=False)
        (folder / "a.sav").write_text("played on", encoding="utf-8")
        out = saves.preview_or_restore_save_snapshot(
            self.tx(), snapshot_id=again["pre_restore_snapshot_id"], dry_run=False
        )
        self.assertEqual([Path(p).name for p in out["kept_files"]], ["a.sav"])
        self.assertEqual((folder / "a.sav").read_text(encoding="utf-8"), "played on")

    def test_undoing_a_restore_into_an_empty_folder(self) -> None:
        folder, snap = self._native_snapshot()
        (folder / "a.sav").unlink()
        first = saves.preview_or_restore_save_snapshot(self.tx(), snapshot_id=snap, dry_run=False)
        saves.preview_or_restore_save_snapshot(
            self.tx(), snapshot_id=first["pre_restore_snapshot_id"], dry_run=False
        )
        self.assertEqual(list(folder.iterdir()), [])

    def test_lost_answer_names_the_safety_backup(self) -> None:
        folder, snap = self._native_snapshot()

        class _Dropped(_Handheld):
            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                if "staged_swaps" in script:
                    return CommandResult(255, "", "Connection reset")
                return super().run_python(script, timeout)

        with self.assertRaisesRegex(SafetyViolationError, r"did not confirm.*pre_restore_\d{8}_\d{6}"):
            saves.preview_or_restore_save_snapshot(_Dropped(extra_env=self.env), snapshot_id=snap, dry_run=False)
        self.assertEqual((folder / "a.sav").read_text(encoding="utf-8"), "old")

    def test_restore_waits_for_other_companions(self) -> None:
        _folder, snap = self._native_snapshot()
        with device_operation(self.tx(), "sd.format"), self.assertRaises(OperationLockedError):
            saves.preview_or_restore_save_snapshot(self.tx(), snapshot_id=snap, dry_run=False)
        self.assertFalse((self.root / "lease" / "device-operation.lock").exists())


class TestMods(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        self.game = self.root / "Game"
        self.mods = self.game / "Mods"
        self.mods.mkdir(parents=True)
        self.kw: dict[str, Any] = {"game_name": "Game", "install_dir": str(self.game)}

    def _mod(self, name: str, files: dict[str, str]) -> Path:
        folder = self.mods / name
        folder.mkdir()
        for leaf, text in files.items():
            (folder / leaf).write_text(text, encoding="utf-8")
        return folder

    def test_failed_anticheat_check_blocks_changes(self) -> None:
        mod_zip = _zip(self.root / "Foo.zip", {"x.txt": "1"})

        class _NoProbe(_Handheld):
            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                if "has_anticheat" in script:
                    return CommandResult(1, "", "timed out")
                return super().run_python(script, timeout)

        with self.assertRaisesRegex(SafetyViolationError, "anti-cheat"):
            engines.install_mod_via_transport(_NoProbe(extra_env=self.env), mod_zip, dry_run=False, **self.kw)
        self.assertEqual(list(self.mods.iterdir()), [])

    def test_a_folder_that_could_not_be_checked_stays_locked_without_claiming_anti_cheat(self) -> None:
        silent = mock.Mock()
        silent.run_python.return_value = CommandResult(1, "", "timed out")
        target = {"id": "custom:mine", "name": "My Game", "install_dir": str(self.game), "adapter": "generic"}

        def look(tx: Any) -> dict[str, Any]:
            return discovery.discover_moddable_games(tx, installed_games=[], custom_targets=[dict(target)])

        locked = look(silent)
        self.assertEqual(locked["active"], [])
        entry = locked["excluded"][0]
        self.assertTrue(entry["anti_cheat_protected"] and entry["anti_cheat_unknown"])
        self.assertIn("could not be checked", entry["exclude_reason"])
        self.assertNotIn("detected", entry["exclude_reason"])
        self.assertEqual([g["name"] for g in look(self.tx())["active"]], ["My Game"])  # the next look can read it
        (self.game / "EasyAntiCheat").mkdir()
        entry = look(self.tx())["excluded"][0]
        self.assertFalse(entry["anti_cheat_unknown"])
        self.assertIn("detected", entry["exclude_reason"])

    def test_partial_removal_is_an_error_that_names_the_backup(self) -> None:
        folder = self._mod("Foo", {"a.txt": "a", "f.txt": "locked"})
        tx = self.tx(prelude=_deny_removal("f.txt"), marker="_partial_removal_message")
        with self.assertRaisesRegex(SafetyViolationError, r"only partly removed.*_remove_Foo"):
            engines.toggle_or_remove_mod_via_transport(tx, mod_name="Foo", action="remove", **self.kw)
        backup_id = engines.list_mod_backups(self.tx())["backups"][0]["backup_id"]
        engines.rollback_mod_backup_via_transport(self.tx(), backup_id=backup_id, dry_run=False)
        self.assertEqual((folder / "a.txt").read_text(encoding="utf-8"), "a")

    def test_failed_install_keeps_the_backup_when_files_could_not_be_put_back(self) -> None:
        folder = self._mod("Foo", {"a.txt": "ORIG_A", "b.txt": "ORIG_B"})
        mod_zip = _zip(self.root / "Foo.zip", {"a.txt": "new", "b.txt": "new"})
        tx = self.tx(
            prelude=_fail_replace("str(b).endswith('b.txt') or '.ally_mod_rb.' in str(a)"), marker="entries_plan"
        )
        with self.assertRaisesRegex(SafetyViolationError, "roll back the mod backup"):
            engines.install_mod_via_transport(tx, mod_zip, dry_run=False, **self.kw)
        backups = engines.list_mod_backups(self.tx())["backups"]
        self.assertEqual(len(backups), 1)
        engines.rollback_mod_backup_via_transport(self.tx(), backup_id=backups[0]["backup_id"], dry_run=False)
        self.assertEqual((folder / "a.txt").read_text(encoding="utf-8"), "ORIG_A")

    def test_rollback_keeps_files_added_since_in_an_undoable_backup(self) -> None:
        mod_zip = _zip(self.root / "Foo.zip", {"x.txt": "v1"})
        tx = self.tx()
        engines.install_mod_via_transport(tx, mod_zip, dry_run=False, **self.kw)
        engines.toggle_or_remove_mod_via_transport(tx, mod_name="Foo", action="disable", **self.kw)
        _zip(mod_zip, {"x.txt": "v2"})
        second = engines.install_mod_via_transport(tx, mod_zip, dry_run=False, **self.kw)
        settings = self.mods / "Foo" / "user_config.json"
        settings.write_text("mine", encoding="utf-8")
        out = engines.rollback_mod_backup_via_transport(tx, backup_id=second["backup_id"], dry_run=False)
        self.assertFalse(settings.exists())
        self.assertEqual((self.game / "Mods.disabled" / "Foo" / "x.txt").read_text(encoding="utf-8"), "v1")

        engines.rollback_mod_backup_via_transport(tx, backup_id=out["pre_rollback_backup_id"], dry_run=False)
        self.assertEqual(settings.read_text(encoding="utf-8"), "mine")
        self.assertEqual((self.mods / "Foo" / "x.txt").read_text(encoding="utf-8"), "v2")
        self.assertFalse((self.game / "Mods.disabled" / "Foo" / "x.txt").exists())

    def test_failed_rollback_puts_everything_back(self) -> None:
        folder = self._mod("Foo", {"a.txt": "old", "b.txt": "old"})
        mod_zip = _zip(self.root / "Foo.zip", {"a.txt": "new", "b.txt": "new"})
        done = engines.install_mod_via_transport(self.tx(), mod_zip, dry_run=False, **self.kw)
        prelude = _fail_replace("str(b).endswith('b.txt') and '.ally_rb.' in str(a)")
        with self.assertRaisesRegex(SafetyViolationError, "Everything was put back"):
            engines.rollback_mod_backup_via_transport(
                self.tx(prelude=prelude, marker="pre_rollback"), backup_id=done["backup_id"], dry_run=False
            )
        self.assertEqual(
            {p.name: p.read_text(encoding="utf-8") for p in folder.iterdir()}, {"a.txt": "new", "b.txt": "new"}
        )

    def test_profile_reports_mods_it_could_not_switch(self) -> None:
        self._mod("Foo", {"x": "1"})
        tx = self.tx()
        engines.toggle_or_remove_mod_via_transport(tx, mod_name="Foo", action="disable", **self.kw)
        engines.save_mod_profile(tx, profile_name="nofoo", **self.kw)
        self._mod("Foo", {"x": "newer copy"})
        for dry_run in (True, False):
            out = engines.apply_mod_profile(tx, profile_name="nofoo", dry_run=dry_run, **self.kw)
            self.assertEqual([s["mod"] for s in out["skipped_mods"]], ["Foo"])
        self.assertTrue(out["partial"])
        self.assertEqual(out["disabled"], [])
        self.assertEqual((self.mods / "Foo" / "x").read_text(encoding="utf-8"), "newer copy")

    def test_profile_failure_restores_the_previous_state(self) -> None:
        self._mod("Aaa", {"x": "1"})
        self._mod("Bbb", {"x": "1"})
        tx = self.tx()
        for name in ("Aaa", "Bbb"):
            engines.toggle_or_remove_mod_via_transport(tx, mod_name=name, action="disable", **self.kw)
        engines.save_mod_profile(tx, profile_name="off", **self.kw)
        for name in ("Aaa", "Bbb"):
            engines.toggle_or_remove_mod_via_transport(tx, mod_name=name, action="enable", **self.kw)
        prelude = (
            "import os as _o\n_rn = _o.rename\n"
            "def _r(a, b, *k, **kw):\n"
            "    if str(a).endswith('Bbb'): raise PermissionError(13, 'in use')\n"
            "    return _rn(a, b, *k, **kw)\n"
            "_o.rename = _r\n"
        )
        with self.assertRaisesRegex(SafetyViolationError, "Bbb could not be switched.*put back as it was"):
            engines.apply_mod_profile(
                self.tx(prelude=prelude, marker="pre_switch_"), profile_name="off", dry_run=False, **self.kw
            )
        self.assertEqual(sorted(p.name for p in self.mods.iterdir()), ["Aaa", "Bbb"])

    def _tracked_mod(self) -> Path:
        mod_zip = _zip(self.root / "Loose.zip", {"bin/x64/a.txt": "a", "r6/scripts/b.txt": "b"})
        engines.install_mod_via_transport(self.tx(), mod_zip, dry_run=False, adapter="cyberpunk", **self.kw)
        found = list(self.game.rglob(".ally_companion_mods/*.json"))
        self.assertEqual(len(found), 1)
        return found[0]

    def test_interrupted_tracked_toggle_can_be_finished(self) -> None:
        meta = self._tracked_mod()
        info = json.loads(meta.read_text(encoding="utf-8"))
        base = meta.parent.parent
        kw = {**self.kw, "adapter": "cyberpunk", "mod_name": info["mod_name"]}
        # Power was lost after every file moved but before the manifest was updated.
        for rel in info["files"]:
            dst = meta.parent / ".disabled" / info["mod_name"] / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            (base / rel).rename(dst)
        engines.toggle_or_remove_mod_via_transport(self.tx(), action="disable", **kw)
        self.assertFalse(json.loads(meta.read_text(encoding="utf-8"))["enabled"])
        engines.toggle_or_remove_mod_via_transport(self.tx(), action="enable", **kw)
        self.assertTrue(all((base / rel).is_file() for rel in info["files"]))

    def test_failed_metadata_write_undoes_a_tracked_toggle(self) -> None:
        meta = self._tracked_mod()
        before = meta.read_bytes()
        info = json.loads(before)
        tx = self.tx(prelude=_fail_replace("str(b).endswith('.json')"), marker="tracked_hit")
        with self.assertRaisesRegex(SafetyViolationError, "No space left"):
            engines.toggle_or_remove_mod_via_transport(
                tx, mod_name=info["mod_name"], action="disable", adapter="cyberpunk", **self.kw
            )
        self.assertEqual(meta.read_bytes(), before)
        self.assertTrue(all((meta.parent.parent / rel).is_file() for rel in info["files"]))

    def test_steam_guard_fails_closed_and_preserves_bytes(self) -> None:
        acf = self.root / "appmanifest_10.acf"
        raw = b'"AppState"\r\n{\r\n\t"appid"\t"10"\r\n\t"name"\t"Caf\xe9"\r\n}\r\n'
        acf.write_bytes(raw)
        for tx in (self.tx(ps_stdout=""), mock.Mock(run_powershell=lambda *_a, **_k: CommandResult(1, "", "timeout"))):
            with self.assertRaisesRegex(SafetyViolationError, "Could not check whether Steam"):
                engines.set_steam_update_on_launch_guard(tx, acf_path=str(acf), dry_run=False)
        self.assertEqual(acf.read_bytes(), raw)
        engines.set_steam_update_on_launch_guard(self.tx(), acf_path=str(acf), dry_run=False)
        self.assertEqual(acf.read_bytes(), raw[:-3] + b'\t"AutoUpdateBehavior"\t\t"1"\r\n}\r\n')

    def test_fomod_xml_read_is_capped(self) -> None:
        big = _zip(self.root / "big.zip", {"fomod/ModuleConfig.xml": "<config>" + "a" * 5000 + "</config>"})
        reads: list[int] = []
        real_read = zipfile.ZipExtFile.read

        def _spy(fh: Any, n: int = -1) -> bytes:
            reads.append(n)
            return real_read(fh, n)

        with (
            mock.patch.object(zipfile.ZipExtFile, "read", _spy),
            self.assertRaisesRegex(SafetyViolationError, "XML size"),
        ):
            archive.read_fomod_xml_from_archive(big, max_xml_bytes=1000)
        self.assertNotIn(-1, reads)


class TestSettings(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.json"

    def test_damaged_settings_are_kept_and_reported(self) -> None:
        for data in (b'{"host":"h","devices":[', b'{"host":"h","data_root":"D:\\\\Jos\xe9"}', b"[]"):
            with self.subTest(data=data), mock.patch("sys.stderr"):
                self.path.write_bytes(data)
                cfg = load_config(self.path)
                self.assertIn("damaged", cfg.load_warning)
                save_config(cfg, self.path)
                kept = [p for p in self.path.parent.iterdir() if ".corrupt-" in p.name and p.read_bytes() == data]
                self.assertEqual(len(kept), 1)

    def test_bom_is_accepted(self) -> None:
        self.path.write_bytes(b'\xef\xbb\xbf{"nexus_api_key":"k"}')
        self.assertEqual(load_config(self.path).nexus_api_key, "k")

    def test_unreadable_settings_are_never_replaced(self) -> None:
        self.path.write_text('{"nexus_api_key":"k"}', encoding="utf-8")
        with (
            mock.patch.object(config_mod, "_read_raw_config", return_value=(None, "unreadable")),
            mock.patch("sys.stderr"),
        ):
            cfg = load_config(self.path)
        with self.assertRaisesRegex(SafetyViolationError, "left untouched"):
            save_config(cfg, self.path)
        self.assertIn('"k"', self.path.read_text(encoding="utf-8"))

    def test_two_writers_keep_each_others_changes(self) -> None:
        save_config(CompanionConfig(), self.path)
        first, second = load_config(self.path), load_config(self.path)
        first.nexus_api_key = "from-first"
        save_config(first, self.path)
        second.hidden_features = ["mods"]
        save_config(second, self.path)
        final = load_config(self.path)
        self.assertEqual((final.nexus_api_key, final.hidden_features), ("from-first", ["mods"]))

    def test_write_lock_excludes_other_threads_and_is_reentrant(self) -> None:
        errors: list[Exception] = []

        def _other() -> None:
            try:
                with config_mod.config_write_lock(self.path.parent, timeout=0.1):
                    pass
            except SafetyViolationError as exc:
                errors.append(exc)

        with config_mod.config_write_lock(self.path.parent), config_mod.config_write_lock(self.path.parent):
            worker = threading.Thread(target=_other)
            worker.start()
            worker.join()
        self.assertEqual(len(errors), 1)

    def test_short_writes_do_not_truncate_files(self) -> None:
        target = self.path.with_name("f.json")
        real = os.write
        with mock.patch("os.write", lambda fd, data: real(fd, bytes(data)[:7])):
            safety.write_bytes_atomic(target, b"NEWDATA_LONGER_THAN_SEVEN")
        self.assertEqual(target.read_bytes(), b"NEWDATA_LONGER_THAN_SEVEN")

    def test_files_are_written_exactly(self) -> None:
        """Windows changes line endings in files that are not opened as binary. This fails only there."""
        target = self.path.with_name("f.sav")
        safety.write_bytes_atomic(target, b"one\ntwo\r\nthree\x1a\n")
        self.assertEqual(target.read_bytes(), b"one\ntwo\r\nthree\x1a\n")

    def test_json_int_rejects_everything_but_counts(self) -> None:
        self.assertEqual(safety.json_int(3, "n"), 3)
        for bad in (True, -1, "3", 1.5, None):
            with self.assertRaises(SafetyViolationError):
                safety.json_int(bad, "n")


class TestSyncUploadsAndMedia(_TempCase):
    def _ludusavi_sync(self, **kw: Any) -> dict[str, Any]:
        return sync.sync_save_snapshots(
            self.tx(),
            cfg=CompanionConfig(host="h"),
            device_key="dev",
            remote_saves_dir_override=str(self.backup / "Saves"),
            config_directory=self.root / "cfg",
            **kw,
        )

    def _ludusavi_game(self, save: str) -> Path:
        folder = self.backup / "Saves" / "Hades"
        (folder / "backup-1" / "drive-C").mkdir(parents=True, exist_ok=True)
        (folder / "backup-1" / "drive-C" / "a.sav").write_text(save, encoding="utf-8")
        (folder / "backup-1" / "drive-C" / "same.sav").write_text("same", encoding="utf-8")
        (folder / "mapping.yaml").write_text(f"name: Hades # {save}\n", encoding="utf-8")
        return folder

    def test_ludusavi_backups_are_mirrored_updated_and_keep_one_earlier_copy(self) -> None:
        self._ludusavi_game("one")
        self.assertEqual(self._ludusavi_sync(dry_run=True)["downloaded"], ["Hades"])
        first = self._ludusavi_sync()
        self.assertEqual((first["downloaded"], first["unsupported_items"], first["warnings"]), (["Hades"], [], []))
        mirror = Path(first["local_ludusavi_dir"])
        self.assertEqual(self._ludusavi_sync()["already_synced"], ["Hades"])

        self._ludusavi_game("two")
        second = self._ludusavi_sync()
        self.assertEqual((second["downloaded"], second["conflicts"]), (["Hades"], []))
        self.assertLess(second["bytes_downloaded"], first["bytes_downloaded"] + 1)
        rel = Path("Hades", "backup-1", "drive-C", "a.sav")
        self.assertEqual((mirror / rel).read_text(encoding="utf-8"), "two")
        kept = [p.read_text(encoding="utf-8") for p in mirror.with_name("Ludusavi.previous").glob(f"*/{rel.as_posix()}")]
        self.assertEqual(kept, ["one"])

    def test_failed_ludusavi_download_keeps_the_existing_copy(self) -> None:
        self._ludusavi_game("one")
        mirror = Path(self._ludusavi_sync()["local_ludusavi_dir"])
        self._ludusavi_game("two")
        real = _TempHandheldTransport.download_file

        def _corrupt(tx: Any, remote: str, local: Any, **kw: Any) -> dict[str, Any]:
            res = real(tx, remote, local, **kw)
            if remote.endswith("mapping.yaml"):
                Path(local).write_text("damaged", encoding="utf-8")
            return res

        real_read = sync._SmallFileReader.read

        def _corrupt_batch(reader: Any, path: str) -> bytes | None:
            data = real_read(reader, path)
            return b"damaged" if path.endswith("mapping.yaml") else data

        for patches in (
            (mock.patch.object(_TempHandheldTransport, "download_file", _corrupt), mock.patch.object(sync, "_SMALL_FILE_BYTES", 0)),
            (mock.patch.object(sync._SmallFileReader, "read", _corrupt_batch), contextlib.nullcontext()),
        ):
            with patches[0], patches[1], self.assertRaises(SafetyViolationError):
                self._ludusavi_sync()
            self.assertEqual((mirror / "Hades/backup-1/drive-C/a.sav").read_text(encoding="utf-8"), "one")
            self.assertFalse((mirror.with_name("Ludusavi.incoming") / "Hades").exists())

    def _many_games(self) -> dict[str, bytes]:
        """Three games with 40 small files each, and one file too large for a batch."""
        for game in ("Celeste", "Hades", "Tunic"):
            folder = self.backup / "Saves" / game / "backup-1"
            folder.mkdir(parents=True)
            for n in range(40):
                (folder / f"slot {n} é.sav").write_bytes(f"{game} {n}".encode() * 50)
            (folder.parent / "mapping.yaml").write_text(f"name: {game}\n", encoding="utf-8")
        (self.backup / "Saves" / "Hades" / "backup-1" / "big.sav").write_bytes(os.urandom(sync._SMALL_FILE_BYTES + 1))
        saves = self.backup / "Saves"
        return {p.relative_to(saves).as_posix(): p.read_bytes() for p in saves.rglob("*") if p.is_file()}

    def test_small_saves_travel_together(self) -> None:
        wanted = self._many_games()
        real_run, real_get = _TempHandheldTransport.run_python, _TempHandheldTransport.download_file
        asked: list[str] = []

        def _run(tx: Any, script: str, timeout: int = 30) -> Any:
            asked.append("batch" if "paths = json.loads" in script else "scan")
            return real_run(tx, script, timeout=timeout)

        def _get(tx: Any, remote: str, local: Any, **kw: Any) -> Any:
            asked.append(Path(remote).name)
            return real_get(tx, remote, local, **kw)

        with (
            mock.patch.object(_TempHandheldTransport, "run_python", _run),
            mock.patch.object(_TempHandheldTransport, "download_file", _get),
        ):
            out = self._ludusavi_sync()
        # 124 files. Before, each one had its own connection, which takes about a second on a real handheld.
        self.assertEqual(sorted(asked), ["batch", "big.sav", "scan"])
        mirror = Path(out["local_ludusavi_dir"])
        self.assertEqual({p.relative_to(mirror).as_posix(): p.read_bytes() for p in mirror.rglob("*") if p.is_file()}, wanted)

        shutil.rmtree(self.backup / "Saves")
        self.assertEqual(self._ludusavi_sync()["uploaded"], ["Celeste", "Hades", "Tunic"])
        saves = self.backup / "Saves"
        self.assertEqual({p.relative_to(saves).as_posix(): p.read_bytes() for p in saves.rglob("*") if p.is_file()}, wanted)

    def test_batches_stay_small_and_a_failed_one_falls_back(self) -> None:
        wanted = self._many_games()
        with mock.patch.object(sync, "_BATCH_FILES", 7), mock.patch.object(sync, "_BATCH_BYTES", 2000):
            out = self._ludusavi_sync()
        mirror = Path(out["local_ludusavi_dir"])
        self.assertEqual({p.relative_to(mirror).as_posix(): p.read_bytes() for p in mirror.rglob("*") if p.is_file()}, wanted)
        shutil.rmtree(mirror)
        real = _TempHandheldTransport.run_python
        tried: list[int] = []

        def _no_batches(tx: Any, script: str, timeout: int = 30) -> Any:
            if "paths = json.loads" not in script:
                return real(tx, script, timeout=timeout)
            tried.append(1)
            return CommandResult(1, "", "timed out")

        with mock.patch.object(_TempHandheldTransport, "run_python", _no_batches):
            self._ludusavi_sync()
        self.assertEqual(len(tried), 1)
        self.assertEqual({p.relative_to(mirror).as_posix(): p.read_bytes() for p in mirror.rglob("*") if p.is_file()}, wanted)

    def test_stopping_keeps_whole_games_and_the_next_sync_does_the_rest(self) -> None:
        wanted = self._many_games()

        seen: list[tuple[int, int]] = []

        class _Stop:
            def raise_if_cancelled(self) -> None:
                if len(seen) == 60:
                    raise JobCancelledError("Stopped.")

            def is_cancelled(self) -> bool:
                return False

            def update(self, **kw: Any) -> None:
                if "bytes_done" in kw:
                    seen.append((kw["bytes_done"], kw["bytes_total"]))

        with self.assertRaises(JobCancelledError):
            self._ludusavi_sync(progress=_Stop())
        done = [d for d, _ in seen]
        self.assertEqual((done, {t for _, t in seen}), (sorted(done), {sum(map(len, wanted.values()))}))
        out = self._ludusavi_sync()
        self.assertEqual((out["already_synced"], out["downloaded"]), (["Celeste"], ["Hades", "Tunic"]))
        mirror = Path(out["local_ludusavi_dir"])
        self.assertEqual({p.relative_to(mirror).as_posix(): p.read_bytes() for p in mirror.rglob("*") if p.is_file()}, wanted)

    def test_a_failed_send_never_looks_like_a_finished_backup(self) -> None:
        self._many_games()
        self._ludusavi_sync()
        shutil.rmtree(self.backup / "Saves")
        real = _TempHandheldTransport.upload_file

        def _fail(tx: Any, local: Any, remote: str, **kw: Any) -> Any:
            if Path(remote).name.startswith("slot 7 "):
                raise RuntimeError("the connection dropped")
            return real(tx, local, remote, **kw)

        with mock.patch.object(_TempHandheldTransport, "upload_file", _fail), self.assertRaisesRegex(RuntimeError, "dropped"):
            self._ludusavi_sync()
        self.assertEqual(list((self.backup / "Saves").rglob("mapping.yaml")), [])
        self.assertEqual(self._ludusavi_sync()["uploaded"], ["Celeste", "Hades", "Tunic"])

    def test_ludusavi_backup_missing_from_the_handheld_is_put_back(self) -> None:
        folder = self._ludusavi_game("one")
        self._ludusavi_sync()
        shutil.rmtree(folder)
        self.assertEqual(self._ludusavi_sync()["uploaded"], ["Hades"])
        self.assertEqual((folder / "backup-1/drive-C/a.sav").read_text(encoding="utf-8"), "one")
        self.assertEqual([p.name for p in folder.parent.iterdir()], ["Hades"])
        self.assertEqual(self._ludusavi_sync()["already_synced"], ["Hades"])

    def test_failed_push_can_be_retried(self) -> None:
        mgr = api_transfers.ChunkedTransferManager(
            transport_factory=self.tx, preferred_data_root_fn=lambda: "", bridge_staging_root=self.root / "staging"
        )
        blob = b"z" * (300 * 1024)
        roots = {"inbox": {"path": "D:\\AllyCompanion\\Inbox", "writable": True, "free_bytes": 10**12}}
        env = DiscoveredEnvironment("P", "", [], [], [], [], "D:\\AllyCompanion", "")
        with mock.patch.object(mgr, "_discover_env_and_roots", return_value=(self.tx(), env, roots, False)):
            up = mgr.init_upload(
                root="inbox",
                rel_path="meta.json",
                total_bytes=len(blob),
                sha256=hashlib.sha256(blob).hexdigest(),
                idempotency_key="k1",
            )
            size = up["chunk_size"]
            for n in range(up["total_chunks"]):
                part = blob[n * size : (n + 1) * size]
                mgr.put_chunk(up["upload_id"], n, part, expected_chunk_sha256=hashlib.sha256(part).hexdigest())
            sent: list[bytes] = []

            def _send(_tx: Any, *, local_path: Path, **_k: Any) -> dict[str, Any]:
                sent.append(Path(local_path).read_bytes())
                if len(sent) == 1:
                    raise SafetyViolationError("ssh dropped")
                return {"remote_path": "x"}

            with mock.patch.object(api_transfers, "send_file_to_handheld", side_effect=_send):
                with self.assertRaisesRegex(SafetyViolationError, "ssh dropped"):
                    mgr.complete_upload(up["upload_id"])
                self.assertTrue(mgr.complete_upload(up["upload_id"])["ok"])
        self.assertEqual(sent, [blob, blob])

    def test_media_export_validates_names_and_never_overwrites(self) -> None:
        shots = self.profile / "Pictures" / "Screenshots"
        shots.mkdir(parents=True)
        (shots / "shot.png").write_bytes(b"ORIG")
        home = self.root / "PcHome"
        dest = home / "Pictures" / "Handheld"
        with (
            mock.patch.object(Path, "home", return_value=home),
            mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.root / "pc_cfg")}),
        ):
            tx = self.tx(extra_env={"ALLY_SECONDARY_DRIVE": ""})
            media.export_media_to_local(tx, dest_dir=dest)
            copy = next(dest.rglob("shot.png"))
            copy.write_bytes(b"EDITED")
            media.export_media_to_local(tx, dest_dir=dest)
            self.assertEqual(copy.read_bytes(), b"EDITED")
            self.assertEqual({p.read_bytes() for p in dest.rglob("*.png")}, {b"EDITED", b"ORIG"})
            for bad in (home / "Library" / "x", home / ".ssh", home / "AppData" / "x", self.root / "elsewhere"):
                with self.subTest(bad=bad), self.assertRaises(SafetyViolationError):
                    media.validate_media_export_dir(str(bad))
            for bad_name in ("run.exe", "a.lnk", "../x.png"):
                with self.subTest(bad_name=bad_name), self.assertRaises(SafetyViolationError):
                    media._validate_media_filename(bad_name)


if __name__ == "__main__":
    unittest.main()
