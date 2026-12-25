"""Mods in a folder the person chose. Whatever happens, the game's own files must come back."""

from __future__ import annotations

import contextlib
import io
import json
import os
import random
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from threading import Thread
from typing import Any, ClassVar
from unittest import mock

from ally_companion import __main__ as cli
from ally_companion.config import CompanionConfig
from ally_companion.features.mods import engines, game_rules, known_games, placed
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from ally_companion.web.server import create_server
from tests.test_wave3_mods_ecosystem import _TempHandheldTransport

MOVE = "def _move_item(src, dst):\n"


class _Handheld(_TempHandheldTransport):
    """``fail_at`` makes that move of a file fail, as when a program still uses it. ``die_at`` ends the script there."""

    fail_at = die_at = 0
    fail_too = 0  # a second one, so that taking the change back gets stuck

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        if self.fail_at or self.die_at:
            stop = f"    if _moves[0] in {(self.fail_at, self.fail_too or -1)}: raise PermissionError(13, 'in use')\n    if _moves[0] == {self.die_at}: os._exit(9)\n"
            script = script.replace(MOVE, "_moves = [0]\n" + MOVE + "    _moves[0] += 1\n" + stop, 1)
        return super().run_python(script, timeout)


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.game = self.tmp / "Games" / "Oak Quest"
        self.backups = self.tmp / "AllyCompanion"
        self.backups.mkdir()
        self.own = {"Oak.exe": b"program", "Data/maps/one.map": b"map one", "Data/ui.cfg": b"size=1", "Data/mods/readme.txt": b"hi"}
        self.write(self.own)
        self.tx = _Handheld()
        found = mock.Mock(backup_root=str(self.backups))
        for module in (engines, placed):
            patcher = mock.patch.object(module, "discover_environment", return_value=found)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write(self, files: dict[str, bytes]) -> None:
        for name, data in files.items():
            path = self.game / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def now(self) -> dict[str, bytes]:
        """The game as it sees itself, without this app's own folder."""
        return {
            p.relative_to(self.game).as_posix(): p.read_bytes()
            for p in self.game.rglob("*") if p.is_file() and ".ally_companion_mods" not in p.parts
        }

    def zip(self, files: dict[str, bytes], name: str = "Better Maps.zip") -> Path:
        path = self.tmp / name
        with zipfile.ZipFile(path, "w") as zf:
            for member, data in files.items():
                zf.writestr(member, data)
        return path

    def add(self, archive: Path, folder: str = "Data", *, dry_run: bool = False, **more: Any) -> dict[str, Any]:
        return placed.place_mod(
            self.tx, archive, game_name="Oak Quest", install_dir=str(self.game), folder=folder, dry_run=dry_run, **more
        )

    def switch(self, action: str, name: str = "Better Maps", **more: Any) -> dict[str, Any]:
        return engines.toggle_or_remove_mod_via_transport(
            self.tx, game_name="Oak Quest", install_dir=str(self.game), mod_name=name, action=action, **more
        )

    def undo(self, backup_id: str, **more: Any) -> dict[str, Any]:
        return engines.rollback_mod_backup_via_transport(self.tx, backup_id=backup_id, **{"dry_run": False, **more})

    def mods(self) -> dict[str, bool]:
        return {m["name"]: m["enabled"] for m in engines.list_installed_mods(self.tx, str(self.game))["mods"] if m.get("placed")}


class ReplacedFilesTests(_Case):
    MOD: ClassVar = {"maps/one.map": b"better one", "maps/new.map": b"new"}

    def test_turning_off_and_removing_brings_the_games_own_files_back(self) -> None:
        shown = self.add(self.zip(self.MOD), dry_run=True)
        self.assertEqual((shown["planned_files"], shown["replaced_files"]), (["Data/maps/one.map", "Data/maps/new.map"], ["Data/maps/one.map"]))
        self.assertEqual(self.now(), self.own)
        with_mod = {**self.own, "Data/maps/one.map": b"better one", "Data/maps/new.map": b"new"}
        done = self.add(self.zip(self.MOD))
        self.assertEqual((done["installed_files"], self.now(), self.mods()), (2, with_mod, {"Better Maps": True}))
        self.switch("disable")
        self.assertEqual((self.now(), self.mods()), (self.own, {"Better Maps": False}))
        self.switch("enable")
        self.assertEqual(self.now(), with_mod)
        removed = self.switch("remove")
        self.assertEqual((self.now(), self.mods()), (self.own, {}))
        self.assertFalse((self.game / ".ally_companion_mods").exists())
        self.undo(removed["backup_id"])  # brings the mod back, turned on as it was
        self.assertEqual((self.now(), self.mods()), (with_mod, {"Better Maps": True}))
        self.undo(done["backup_id"])  # and this takes back that it was ever added
        self.assertEqual((self.now(), self.mods()), (self.own, {}))

    def test_a_file_the_game_replaced_in_an_update_is_not_overwritten_with_an_older_one(self) -> None:
        self.add(self.zip(self.MOD))
        self.write({"Data/maps/one.map": b"map one, version 2"})
        out = self.switch("disable")
        self.assertEqual(self.now()["Data/maps/one.map"], b"map one, version 2")
        self.assertRegex(out["warnings"][0], "1 file changed since .*Data/maps/one.map")
        self.switch("enable")
        self.assertEqual(self.now()["Data/maps/one.map"], b"map one, version 2")
        self.switch("remove")
        self.assertEqual(self.now(), {**self.own, "Data/maps/one.map": b"map one, version 2"})

    def test_an_update_of_the_game_while_the_mod_is_off_is_what_comes_back(self) -> None:
        self.add(self.zip(self.MOD))
        self.switch("disable")
        newer = {"Data/maps/one.map": b"map one, version 2", "Data/maps/new.map": b"the game has this now too"}
        self.write(newer)
        self.switch("enable")
        self.assertEqual(self.now()["Data/maps/new.map"], b"new")
        self.switch("disable")
        self.assertEqual(self.now(), {**self.own, **newer})

    def test_settings_the_mod_brought_and_someone_changed_go_with_the_mod(self) -> None:
        self.add(self.zip({"new.cfg": b"a=1"}))
        self.write({"Data/new.cfg": b"a=2"})
        self.switch("disable")
        self.assertEqual(self.now(), self.own)
        self.switch("enable")
        self.assertEqual(self.now()["Data/new.cfg"], b"a=2")

    def test_a_new_version_takes_the_place_of_the_earlier_one(self) -> None:
        self.add(self.zip(self.MOD, "Better Maps-1234-1-0-1766500000.zip"))
        archive = self.zip({"ui.cfg": b"size=9"}, "Better Maps-1234-2-1b-1766600000 (1).zip")
        self.assertTrue(self.add(archive, dry_run=True)["updates"])
        done = self.add(archive)
        self.assertEqual((self.now(), self.mods()), ({**self.own, "Data/ui.cfg": b"size=9"}, {"Better Maps": True}))
        self.undo(done["backup_id"])
        self.assertEqual(self.now(), {**self.own, "Data/maps/one.map": b"better one", "Data/maps/new.map": b"new"})

    def test_two_mods_with_the_same_file_are_not_mixed_up(self) -> None:
        self.add(self.zip(self.MOD))
        other = self.zip({"maps/ONE.map": b"other one"}, "Other Maps.zip")
        with self.assertRaisesRegex(SafetyViolationError, "Better Maps uses some of the same files"):
            self.add(other)
        self.switch("disable")
        self.add(other)
        with self.assertRaisesRegex(SafetyViolationError, "Other Maps uses the same file"):
            self.switch("enable")
        self.switch("remove", "Other Maps")
        self.assertEqual(self.now(), self.own)

    def test_only_folders_the_mod_made_go_with_it(self) -> None:
        (self.game / "Data" / "empty").mkdir()
        self.add(self.zip({"empty/a.txt": b"a", "deep/er/b.txt": b"b"}))
        self.switch("remove")
        self.assertEqual((self.game / "Data" / "empty").is_dir(), True)
        self.assertFalse((self.game / "Data" / "deep").exists())

    def test_profiles_switch_these_mods_too(self) -> None:
        kw: dict[str, Any] = {"game_name": "Oak Quest", "install_dir": str(self.game)}
        self.add(self.zip(self.MOD))
        engines.save_mod_profile(self.tx, profile_name="With maps", **kw)
        self.switch("disable")
        engines.save_mod_profile(self.tx, profile_name="Plain", **kw)
        engines.apply_mod_profile(self.tx, profile_name="With maps", dry_run=False, **kw)
        self.assertEqual(self.mods(), {"Better Maps": True})
        self.tx.fail_at = 3
        with self.assertRaisesRegex(SafetyViolationError, "Everything was put back"):
            engines.apply_mod_profile(self.tx, profile_name="Plain", dry_run=False, **kw)
        self.tx.fail_at = 0
        self.assertEqual((self.mods(), self.now()["Data/maps/one.map"]), ({"Better Maps": True}, b"better one"))
        engines.apply_mod_profile(self.tx, profile_name="Plain", dry_run=False, **kw)
        self.assertEqual((self.mods(), self.now()), ({"Better Maps": False}, self.own))


class InterruptedTests(_Case):
    MOD = ReplacedFilesTests.MOD
    NEXT: ClassVar = {"maps/one.map": b"best one", "ui.cfg": b"size=2"}

    def _state(self) -> tuple[dict[str, bytes], dict[str, bool]]:
        return self.now(), self.mods()

    def test_a_file_in_use_at_any_step_leaves_everything_as_it_was(self) -> None:
        self.add(self.zip(self.MOD))
        on = self._state()
        steps = {
            "disable": lambda: self.switch("disable"), "remove": lambda: self.switch("remove"), "update": lambda: self.add(self.zip(self.NEXT)),
        }
        for what, change in steps.items():
            failed = 0
            for self.tx.fail_at in range(1, 30):
                with self.subTest(what=what, at=self.tx.fail_at):
                    try:
                        change()
                    except SafetyViolationError as exc:
                        failed += 1
                        self.assertIn("Everything was put back", str(exc))
                        self.tx.fail_at = 0
                        self.assertEqual(self._state(), on)
                        continue
                    break
            self.assertGreater(failed, 2, what)
            self.tx.fail_at = 0
            if self._state() != on:
                for name in self.mods():
                    self.switch("remove", name)
                self.assertEqual(self.now(), self.own)
                self.add(self.zip(self.MOD))

    def test_a_handheld_that_goes_off_at_any_step_loses_nothing(self) -> None:
        """Only the switch itself: it is finished or taken back by choosing on or off again, or by removing the mod."""
        for start, action in ((True, "disable"), (False, "enable")):
            for then in ("enable", "disable", "remove"):
                for at in range(1, 5):
                    with self.subTest(action=action, then=then, at=at):
                        self.add(self.zip(self.MOD))
                        if not start:
                            self.switch("disable")
                        self.tx.die_at = at
                        try:
                            self.switch(action)
                        except SafetyViolationError:
                            rows = engines.list_installed_mods(_Handheld(), str(self.game))["mods"]
                            self.assertTrue(any(m.get("unfinished") for m in rows) or at == 1)
                        self.tx.die_at = 0
                        self.switch(then)
                        if then == "enable":
                            self.assertEqual(self.now(), {**self.own, "Data/maps/one.map": b"better one", "Data/maps/new.map": b"new"})
                            self.switch("disable")
                        self.assertEqual(self.now(), self.own)
                        if then != "remove":
                            self.switch("remove")
                        self.assertEqual((self.now(), self.mods()), (self.own, {}))

    def test_a_handheld_that_goes_off_after_a_game_update_keeps_the_updated_file(self) -> None:
        newer = {**self.own, "Data/maps/one.map": b"map one, version 2"}
        for at in range(1, 4):
            for then in ("enable", "disable", "remove"):
                with self.subTest(at=at, then=then):
                    self.write(self.own)
                    self.add(self.zip(self.MOD))
                    self.write({"Data/maps/one.map": b"map one, version 2"})
                    self.tx.die_at = at
                    with contextlib.suppress(SafetyViolationError):
                        self.switch("disable")
                    self.tx.die_at = 0
                    for action in dict.fromkeys((then, "disable", "enable", "remove")):
                        if self.mods():
                            self.switch(action)
                    self.assertEqual(self.now(), newer)

    def test_a_handheld_that_goes_off_while_a_mod_is_added_or_updated(self) -> None:
        for first in (False, True):
            for at in range(1, 12):
                with self.subTest(update=first, at=at):
                    if first:
                        self.add(self.zip(self.MOD))
                    self.tx.die_at = at
                    with contextlib.suppress(SafetyViolationError):
                        self.add(self.zip(self.NEXT))
                    self.tx.die_at = 0
                    self.add(self.zip(self.NEXT))  # trying again works
                    self.assertEqual(self.now(), {**self.own, "Data/maps/one.map": b"best one", "Data/ui.cfg": b"size=2"})
                    self.switch("remove")
                    self.assertEqual((self.now(), self.mods()), (self.own, {}))

    def test_anything_in_any_order_ends_with_the_games_newest_files(self) -> None:
        dice = random.Random(140)
        names = ["maps/one.map", "ui.cfg", "maps/new.map", "x/y.bin", "mods/readme.txt", "new.json"]
        for round_ in range(6):
            game = dict(self.own)
            backups: list[str] = []
            for step in range(14):
                self.tx.fail_at = dice.choice([0, 0, 0, 1, 2, 3, 5, 8])
                self.tx.fail_too = self.tx.fail_at + dice.choice([0, 0, 1, 2, 3])
                self.tx.die_at = 0 if self.tx.fail_at else dice.choice([0, 0, 0, 1, 2, 3, 4, 6, 9])
                mod = f"Mod {dice.choice('AB')}"
                what = dice.choice(["add", "add", "enable", "disable", "remove", "undo", "undo", "game"])
                try:
                    if what == "add":
                        files = {n: f"{mod} {step}".encode() for n in dice.sample(names, dice.randint(1, 4))}
                        backups.append(self.add(self.zip(files, f"{mod}.zip"))["backup_id"])
                    elif what == "undo" and backups:
                        self.undo(dice.choice(backups))
                    elif what == "game":
                        # Steam writes its own file, whatever is there.
                        name = "Data/" + dice.choice(names)
                        game[name] = f"game {round_} {step}".encode()
                        self.write({name: game[name]})
                    elif what != "undo":
                        out = self.switch(what, mod)
                        backups += [out["backup_id"]] if what == "remove" else []
                except SafetyViolationError:
                    pass  # in use, or the handheld went off
            self.tx.fail_at = self.tx.fail_too = self.tx.die_at = 0
            while self.mods():
                self.switch("remove", next(iter(self.mods())))
            self.assertEqual(self.now(), game, f"round {round_}")
            for path in self.game.rglob("*"):
                if path.is_file():
                    path.unlink()
            self.write(self.own)


class NothingOfTheGameIsLostTests(_Case):
    """Each of these once lost a file of the game, or put an older one in its place."""

    def end(self, *names: str) -> None:
        for name in names or ("Better Maps",):
            self.switch("remove", name)

    def test_only_the_short_names_of_the_apps_own_folder_are_refused(self) -> None:
        for name in ("Alternate Start~2", "ALTERN~1"):
            self.add(self.zip({"Alps~1/a.txt": b"a", "b.txt": b"b"}, f"{name}.zip"), folder="")
            with_mod = self.now()
            gone = self.switch("remove", name, dry_run=False)
            self.undo(gone["backup_id"])
            self.assertEqual((self.now(), self.mods()[name]), (with_mod, True))
            self.switch("remove", name, dry_run=False)
        for top in ("ALLY_C~1", "AL3F9C~2"):
            with self.assertRaises(Exception):  # noqa: B017 - one check stops it here and one on the handheld
                self.add(self.zip({f"{top}/placed/a.txt": b"a", "b.txt": b"b"}), folder="", own_folder=False)
        self.assertEqual(self.now(), self.own)

    def test_the_list_works_for_every_game_with_a_loader(self) -> None:
        for steam, name in (("489830", "SKSE64"), ("2522120", "MelonLoader")):
            loader = game_rules.loader_files("", steam)
            assert loader is not None
            self.assertEqual(loader[0], name)
            found = engines.list_installed_mods(self.tx, str(self.game), loader=loader)["loader"]
            self.assertEqual((found["name"], found["installed"]), (name, False))
        for rel in (game_rules.loader_files("", "489830") or [])[1]:
            (self.game / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.game / rel).write_bytes(b"x")
        self.assertTrue(engines.list_installed_mods(self.tx, str(self.game), loader=game_rules.loader_files("", "489830"))["loader"]["installed"])

    def test_a_failure_that_cannot_be_taken_back(self) -> None:
        """The second file is in use, and then the first one is held open while it should go back."""
        self.tx.fail_at, self.tx.fail_too = 4, 5  # stage, original away, mod in, then the second original
        with self.assertRaisesRegex(SafetyViolationError, "could not be put back.*turn the mod off"):
            self.add(self.zip({"maps/one.map": b"better", "ui.cfg": b"size=9"}))
        self.tx.fail_at = self.tx.fail_too = 0
        self.assertEqual(self.now()["Data/maps/one.map"], b"better")
        row = engines.list_installed_mods(self.tx, str(self.game))["mods"][0]
        self.assertEqual((row["name"], row["unfinished"]), ("Better Maps", True))
        self.switch("disable")
        self.assertEqual(self.now(), self.own)
        self.end()
        self.assertEqual(self.now(), self.own)

    def test_an_update_stuck_halfway(self) -> None:
        self.add(self.zip({"maps/one.map": b"better", "ui.cfg": b"size=9"}))
        real = _TempHandheldTransport.run_python

        def _held(tx: _TempHandheldTransport, script: str, timeout: int = 30) -> CommandResult:
            """A scanner holds a new file in "off", so neither it nor the folders above it can be moved."""
            keep = (
                "    plain = src.replace(os.sep, '/')\n"
                "    if '.new-' in plain:\n        _new[0] = 1\n"
                "    elif _new[0] and any(plain.endswith(end) for end in ('/Better Maps', '/off/Data/ui.cfg')):\n"
                "        raise PermissionError(13, 'in use', src)\n"
            )
            return real(tx, script.replace(MOVE, "_new = [0]\n" + MOVE + keep, 1), timeout)

        with mock.patch.object(_TempHandheldTransport, "run_python", _held), self.assertRaises(SafetyViolationError):
            self.add(self.zip({"maps/one.map": b"best", "ui.cfg": b"size=10"}))
        self.end()
        self.assertEqual(self.now(), self.own)

    @unittest.skipUnless(os.name == "nt", "only Windows refuses to move an open file")
    def test_files_that_are_really_open(self) -> None:
        self.add(self.zip({"maps/one.map": b"better", "ui.cfg": b"size=9"}))
        on = self.now()
        for name in ("Data/maps/one.map", "Data/ui.cfg"):
            for action in ("disable", "remove"):
                with self.subTest(name=name, action=action):
                    with (self.game / name).open("rb"), self.assertRaisesRegex(SafetyViolationError, "is in use or protected. Close the game"):
                        self.switch(action)
                    self.assertEqual((self.now(), self.mods()), (on, {"Better Maps": True}))
        self.switch("disable")
        with (self.game / "Data/ui.cfg").open("rb"), self.assertRaisesRegex(SafetyViolationError, "in use"):
            self.switch("enable")
        self.assertEqual((self.now(), self.mods()), (self.own, {"Better Maps": False}))
        self.end()
        self.assertEqual(self.now(), self.own)

    def test_what_the_game_had_before_is_in_the_backup(self) -> None:
        self.add(self.zip({"ui.cfg": b"size=9", "a.txt": b"a"}))
        self.write({"Data/ui.cfg": b"size=9 and more"})
        self.switch("disable")
        gone = self.switch("remove")["backup_id"]
        self.assertEqual(self.now()["Data/ui.cfg"], b"size=9 and more")
        self.assertIn(self.own["Data/ui.cfg"], [p.read_bytes() for p in (self.backups / "ModBackups" / gone / "files").iterdir()])
        self.undo(gone)
        again = self.switch("remove")["backup_id"]
        self.assertIn(self.own["Data/ui.cfg"], [p.read_bytes() for p in (self.backups / "ModBackups" / again / "files").iterdir()])

    def test_a_mod_whose_switch_was_cut_off_still_counts_as_in_use(self) -> None:
        self.add(self.zip({"ui.cfg": b"A", "z.txt": b"z"}, "A.zip"))
        self.switch("disable", "A")
        self.tx.die_at = 3
        with self.assertRaises(SafetyViolationError):
            self.switch("enable", "A")
        self.tx.die_at = 0
        self.assertEqual(self.now()["Data/ui.cfg"], b"A")
        with self.assertRaisesRegex(SafetyViolationError, "A uses some of the same files"):
            self.add(self.zip({"ui.cfg": b"B"}, "B.zip"))
        self.switch("disable", "A")
        self.add(self.zip({"ui.cfg": b"B"}, "B.zip"))
        self.end("A", "B")
        self.assertEqual(self.now(), self.own)

    def test_a_missing_file_of_the_mod_is_not_replaced_by_the_games(self) -> None:
        self.add(self.zip({"maps/one.map": b"better"}))
        (self.game / "Data/maps/one.map").unlink()
        self.switch("disable")
        self.assertEqual(self.now(), self.own)
        with self.assertRaisesRegex(SafetyViolationError, "A file of this mod is missing: Data/maps/one.map"):
            self.switch("enable")
        self.end()
        self.assertEqual(self.now(), self.own)

    def test_a_newer_file_of_the_game_wins_over_an_edited_one_of_the_mod(self) -> None:
        self.add(self.zip({"new.cfg": b"a=1"}))
        self.write({"Data/new.cfg": b"a=2"})
        self.switch("disable")
        self.write({"Data/new.cfg": b"the game's"})
        self.switch("enable")
        self.assertEqual(self.now()["Data/new.cfg"], b"a=2")
        self.switch("disable")
        self.end()
        self.assertEqual(self.now(), {**self.own, "Data/new.cfg": b"the game's"})

    def test_a_file_the_game_adds_in_an_update_stays(self) -> None:
        self.add(self.zip({"new.map": b"new", "b.map": b"b"}))
        self.write({"Data/new.map": b"the game has this now too"})
        self.assertIn("Data/new.map", self.switch("disable")["warnings"][0])
        self.end()
        self.assertEqual(self.now(), {**self.own, "Data/new.map": b"the game has this now too"})

    def test_a_cut_off_add_of_new_files_is_noticed(self) -> None:
        self.tx.die_at = 3  # stage, first file, second file
        with self.assertRaises(SafetyViolationError):
            self.add(self.zip({"a.map": b"a", "b.map": b"b"}))
        self.tx.die_at = 0
        self.assertEqual(self.now()["Data/a.map"], b"a")
        self.assertTrue(engines.list_installed_mods(self.tx, str(self.game))["mods"][0]["unfinished"])
        self.end()
        self.assertEqual(self.now(), self.own)

    def test_one_broken_mod_does_not_stop_the_others(self) -> None:
        for name in ("A", "B", "C"):
            self.add(self.zip({f"{name}.map": name.encode()}, f"{name}.zip"))
        (self.game / ".ally_companion_mods/placed/A/mod.json").write_text("", encoding="utf-8")
        (self.game / "Data/B.map").unlink()
        (self.game / "Data/B.map").mkdir()
        rows = {m["name"]: m for m in engines.list_installed_mods(self.tx, str(self.game))["mods"] if m.get("placed")}
        self.assertIn("notes about A are damaged", rows["A"]["problem"])
        with self.assertRaisesRegex(SafetyViolationError, "notes about A are damaged"):
            self.switch("disable", "A")
        self.switch("disable", "C")
        self.assertNotIn("Data/C.map", self.now())
        self.end("B")
        self.assertTrue((self.game / "Data/B.map").is_dir())

    def test_a_mod_inside_another_one_does_not_hide_it(self) -> None:
        big = self.game / "Mods" / "Big"
        big.mkdir(parents=True)
        (big / "big.txt").write_bytes(b"big")
        self.add(self.zip({"patch.txt": b"p"}, "Patch.zip"), "Mods/Big")
        names = [m["name"] for m in engines.list_installed_mods(self.tx, str(self.game))["mods"]]
        self.assertEqual(sorted(names), ["Big", "Patch"])
        for action in ("disable", "remove"):
            with self.assertRaisesRegex(SafetyViolationError, "Patch has files in this mod. Turn Patch off first"):
                self.switch(action, "Big")
        self.switch("disable", "Patch")
        self.switch("disable", "Big")
        self.assertTrue((self.game / "Mods.disabled/Big/big.txt").is_file())
        for action in ("enable", "disable"):  # Big keeps its row, whether Patch is on or off
            self.switch(action, "Patch")
            rows = {m["name"]: m["enabled"] for m in engines.list_installed_mods(self.tx, str(self.game))["mods"]}
            self.assertEqual(rows, {"Big": False, "Patch": action == "enable"})

    def test_a_mod_in_its_own_folder_is_listed_once_and_profiles_leave_it_off(self) -> None:
        kw: dict[str, Any] = {"game_name": "Oak Quest", "install_dir": str(self.game)}
        self.add(self.zip({"cool.txt": b"cool"}, "Cool.zip"), "Mods", own_folder=True)
        self.write({"Mods/Cool/config.json": b"{}"})  # the game writes this
        for action in ("enable", "disable"):
            if action == "disable":
                self.switch(action, "Cool")
            self.assertEqual([m["name"] for m in engines.list_installed_mods(self.tx, str(self.game))["mods"]], ["Cool"])
        engines.save_mod_profile(self.tx, profile_name="Plain", **kw)
        engines.apply_mod_profile(self.tx, profile_name="Plain", dry_run=False, **kw)
        self.assertEqual(self.mods(), {"Cool": False})

    def test_a_profile_turns_a_mod_and_the_one_inside_it_off_and_on(self) -> None:
        kw: dict[str, Any] = {"game_name": "Oak Quest", "install_dir": str(self.game)}
        self.write({"Mods/Aaa/a.txt": b"a", "Mods/Zzz/z.txt": b"z"})
        self.add(self.zip({"patch.txt": b"p"}, "Patch.zip"), "Mods/Aaa")
        engines.save_mod_profile(self.tx, profile_name="All", **kw)
        self.switch("disable", "Patch")
        self.switch("disable", "Aaa")
        engines.save_mod_profile(self.tx, profile_name="Few", **kw)
        for name, on in (("All", True), ("Few", False), ("All", True)):
            engines.apply_mod_profile(self.tx, profile_name=name, dry_run=False, **kw)
            rows = {m["name"]: m["enabled"] for m in engines.list_installed_mods(self.tx, str(self.game))["mods"]}
            self.assertEqual(rows, {"Aaa": on, "Patch": on, "Zzz": True}, name)

    def test_a_mod_of_the_older_kind_is_not_moved_from_under_it(self) -> None:
        old = self.zip({"r/one.txt": b"old", "s/two.txt": b"old"}, "Old.zip")
        engines.install_mod_via_transport(self.tx, old, game_name="Oak Quest", install_dir=str(self.game), dry_run=False)
        name = next(m["name"] for m in engines.list_installed_mods(self.tx, str(self.game))["mods"])
        place = next(p for p in self.now() if p.endswith("one.txt")).rpartition("/")[0]
        self.add(self.zip({"one.txt": b"new"}, "New.zip"), place)
        with self.assertRaisesRegex(SafetyViolationError, "New has files in this mod"):
            self.switch("disable", name)
        self.switch("remove", "New")
        self.switch("disable", name)

    def test_only_settings_of_the_mod_go_with_it(self) -> None:
        self.add(self.zip({"lang.json": b"mod", "new.cfg": b"a=1"}))
        self.write({"Data/lang.json": b"the game's", "Data/new.cfg": b"a=2"})
        gone = self.switch("remove")
        self.assertRegex(" ".join(gone["warnings"]), "newer version was left in place: Data/lang.json.*Settings changed .*backup: Data/new.cfg")
        self.assertEqual(self.now(), {**self.own, "Data/lang.json": b"the game's"})
        self.undo(gone["backup_id"])
        self.assertEqual(self.now()["Data/new.cfg"], b"a=2")
        self.assertNotIn("warnings", self.switch("remove"))  # the backup knows the changed file

    def test_the_games_file_is_not_taken_for_settings_that_someone_deleted(self) -> None:
        self.add(self.zip({"ui.cfg": b"size=9", "z.map": b"z"}))
        (self.game / "Data/ui.cfg").unlink()
        self.tx.die_at = 2  # the original is back, and the note about that is not written yet
        with self.assertRaises(SafetyViolationError):
            self.switch("disable")
        self.tx.die_at = 0
        self.switch("disable")
        self.assertEqual(self.now(), self.own)
        self.switch("enable")  # deleting settings to start afresh is common, so this is not an error
        self.assertEqual(self.now(), {**self.own, "Data/z.map": b"z"})
        self.end()
        self.assertEqual(self.now(), self.own)

    def test_backups_stay_only_when_something_changed(self) -> None:
        self.add(self.zip({"maps/one.map": b"better", "ui.cfg": b"size=9"}))
        folder = self.backups / "ModBackups"
        count = len(list(folder.iterdir()))
        self.tx.fail_at = 5  # the folder of the mod
        with self.assertRaisesRegex(SafetyViolationError, "Everything was put back"):
            self.switch("remove")
        self.assertEqual(len(list(folder.iterdir())), count)
        self.tx.fail_too = 6
        with self.assertRaisesRegex(SafetyViolationError, "could not be put back"):
            self.switch("remove")
        self.assertEqual(len(list(folder.iterdir())), count + 1)
        self.tx.fail_at = self.tx.fail_too = 0
        self.end()
        self.assertEqual(self.now(), self.own)

    def test_profiles_can_swap_two_mods_with_the_same_file(self) -> None:
        kw: dict[str, Any] = {"game_name": "Oak Quest", "install_dir": str(self.game)}
        self.add(self.zip({"ui.cfg": b"A"}, "A.zip"))
        engines.save_mod_profile(self.tx, profile_name="With A", **kw)
        self.switch("disable", "A")
        self.add(self.zip({"ui.cfg": b"B"}, "B.zip"))
        engines.apply_mod_profile(self.tx, profile_name="With A", dry_run=False, **kw)
        self.assertEqual((self.mods(), self.now()["Data/ui.cfg"]), ({"A": True, "B": False}, b"A"))
        self.end("A", "B")
        self.assertEqual(self.now(), self.own)

    def test_a_mod_set_aside_when_the_power_went_comes_back(self) -> None:
        self.add(self.zip({"a.map": b"a"}))
        root = self.game / ".ally_companion_mods" / "placed"
        self.switch("disable")
        (root / "Better Maps").rename(root / ".aside-12ab34cd")
        for left in (".new-12ab34cd/off/a", ".new-22ab34cd/older/b", ".new-32ab34cd/originals/c", ".aside-42ab34cd/older/d"):
            (root / left).parent.mkdir(parents=True)
            (root / left).write_bytes(b"x")
        self.add(self.zip({"b.map": b"b"}, "Other.zip"))
        self.assertEqual(self.mods(), {"Better Maps": False, "Other": True})
        # A folder with an original of the game in it is never deleted.
        self.assertEqual(sorted(p.name for p in root.iterdir()), [".aside-42ab34cd", ".new-32ab34cd", "Better Maps", "Other"])


class SafePlacesTests(_Case):
    def test_only_folders_inside_the_game_are_taken(self) -> None:
        for bad in ("../Other", "Data/../../x", "C:/Windows", "/etc", "\\\\pc\\share", "Data/.ally_companion_mods", "Data/CON"):
            with self.subTest(folder=bad), self.assertRaises(SafetyViolationError):
                self.add(self.zip({"a.txt": b"a"}), bad)
        self.assertEqual(self.now(), self.own)
        self.assertEqual(placed.clean_folder("Data\\maps\\"), "Data/maps")

    @unittest.skipIf(os.name == "nt", "making links needs a special right on Windows")
    def test_nothing_goes_through_a_link(self) -> None:
        elsewhere = self.tmp / "Saves"
        elsewhere.mkdir()
        (self.game / "Data" / "link").symlink_to(elsewhere, target_is_directory=True)
        with self.assertRaisesRegex(SafetyViolationError, "link to another place"):
            self.add(self.zip({"a.txt": b"a"}), "Data/link")
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertNotIn("Data/link", placed.look(self.tx, str(self.game))["folders"])

    def test_anti_cheat_is_looked_for_before_every_change(self) -> None:
        done = self.add(self.zip({"a.txt": b"a"}))
        (self.game / "EasyAntiCheat").mkdir()
        before = self.now()
        for change in (lambda: self.add(self.zip({"b.txt": b"b"})), lambda: self.switch("disable"), lambda: self.undo(done["backup_id"])):
            with self.assertRaisesRegex(SafetyViolationError, "(?i)anti-cheat"):
                change()
        with self.assertRaisesRegex(SafetyViolationError, "(?i)anti-cheat"):
            placed.choose_place(self.tx, self.zip({"b.txt": b"b"}), game_name="Oak Quest", install_dir=str(self.game))
        self.assertEqual(self.now(), before)

    def test_a_damaged_backup_or_note_changes_nothing(self) -> None:
        self.add(self.zip({"ui.cfg": b"size=3"}))
        removed = self.switch("remove")["backup_id"]
        (self.backups / "ModBackups" / removed / "files" / "0.bak").write_bytes(b"damaged")
        with self.assertRaisesRegex(SafetyViolationError, "missing or damaged"):
            self.undo(removed)
        self.assertEqual((self.now(), self.mods()), (self.own, {}))
        self.add(self.zip({"ui.cfg": b"size=3"}))
        note = self.game / ".ally_companion_mods" / "placed" / "Better Maps" / "mod.json"
        note.write_text(json.dumps({**json.loads(note.read_text(encoding="utf-8")), "files": {"../../x": "0"}}), encoding="utf-8")
        with self.assertRaisesRegex(SafetyViolationError, "not a name for a file"):
            self.switch("disable")
        self.assertEqual(self.now()["Data/ui.cfg"], b"size=3")

    def test_versions_before_this_one_leave_these_mods_alone(self) -> None:
        """They look for *.json in the app's folder in the game, and refuse a backup without a list of entries."""
        backup = self.add(self.zip({"ui.cfg": b"size=3"}))["backup_id"]
        self.assertEqual([p.name for p in (self.game / ".ally_companion_mods").iterdir()], ["placed"])
        manifest = json.loads((self.backups / "ModBackups" / backup / "manifest.json").read_text(encoding="utf-8"))
        self.assertFalse({"entries", "created_files", "install_dir"} & set(manifest))


class PageAndCommandLineTests(_Case):
    def setUp(self) -> None:
        super().setUp()
        env = mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.tmp / "cfg")})
        env.start()
        self.addCleanup(env.stop)

    def ask(self, path: str, body: Any, **headers: str) -> dict[str, Any]:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        request = urllib.request.Request(f"http://127.0.0.1:{self.state.port}{path}", data=data, headers={"X-Ally-Token": self.state.token, **headers})
        try:
            with urllib.request.urlopen(request, timeout=60) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return json.loads(exc.read())

    def serve(self) -> None:
        server, self.state = create_server(port=0, cfg=CompanionConfig(), transport_override=self.tx)  # type: ignore[arg-type]
        Thread(target=server.serve_forever, daemon=True).start()
        for stop in (self.state.cleanup, server.server_close, server.shutdown):
            self.addCleanup(stop)

    def test_from_the_upload_to_undo_on_the_page(self) -> None:
        self.serve()
        game = {"game_id": "", "game_name": "Oak Quest", "install_dir": str(self.game), "adapter": "generic"}
        questions = (
            "<config><moduleName>Maps</moduleName><installSteps><installStep name='Size'><optionalFileGroups><group name='Size' type='SelectExactlyOne'>"
            "<plugins><plugin name='Small'><files><file source='small.map' destination='maps/one.map'/></files></plugin>"
            "<plugin name='Big'><files><file source='big.map' destination='maps/one.map'/></files></plugin></plugins>"
            "</group></optionalFileGroups></installStep></installSteps></config>"
        )
        archive = self.zip({"small.map": b"small", "big.map": b"big", "fomod/ModuleConfig.xml": questions.encode()})
        staged = self.ask("/api/mods/stage", archive.read_bytes(), **{
            "X-File-Name": "Better%20Maps.zip", "X-Game-Name": "Oak%20Quest", "X-Install-Dir": urllib.parse.quote(str(self.game)), "X-Adapter": "generic",
        })
        self.assertTrue(staged["choose_folder"] and staged["has_fomod"], staged)
        chosen = {**game, "stage_id": staged["stage_id"], "fomod_selections": {"0:0": ["Big"]}}
        found = self.ask("/api/mods/places", chosen)
        self.assertEqual(found["suggestions"][0]["folder"], "Data", found)  # it has a maps folder too
        chosen.update(folder="Data", own_folder=found["suggestions"][0]["own_folder"])
        plan = self.ask("/api/mods/install-staged", {**chosen, "dry_run": True})
        self.assertEqual((plan["planned_files"], plan["replaced_files"]), (["Data/maps/one.map"], ["Data/maps/one.map"]))
        self.assertEqual(self.now(), self.own)
        self.tx.fail_at = 2
        self.assertIn("Everything was put back", self.ask("/api/mods/install-staged", {**chosen, "dry_run": False})["error"])
        self.tx.fail_at = 0
        done = self.ask("/api/mods/install-staged", {**chosen, "dry_run": False})  # the file is still there for another try
        self.assertEqual((done["installed_files"], self.now()["Data/maps/one.map"]), (1, b"big"), done)
        self.assertIn("no longer ready", self.ask("/api/mods/install-staged", {**chosen, "dry_run": False})["error"])
        self.assertTrue(self.ask("/api/mods/rollback", {"backup_id": done["backup_id"], "dry_run": False})["ok"])
        self.assertEqual(self.now(), self.own)

    def test_a_game_known_for_anti_cheat_needs_an_extra_yes(self) -> None:
        archive, number = self.zip({"a.txt": b"a"}), min(placed.ANTI_CHEAT_STEAM_IDS)
        self.assertTrue(placed.choose_place(self.tx, archive, game_id=number, game_name="Oak Quest", install_dir=str(self.game))["known_anti_cheat"])
        self.add(archive, game_id=number, dry_run=True)
        with self.assertRaisesRegex(SafetyViolationError, "known to use anti-cheat"):
            self.add(archive, game_id=number)
        self.assertEqual(self.now(), self.own)
        self.add(archive, game_id=number, accept_anti_cheat=True)
        self.assertEqual(self.now()["Data/a.txt"], b"a")

    def test_the_command_line_asks_for_the_folder(self) -> None:
        archive = str(self.zip({"a.txt": b"a"}))
        out = io.StringIO()
        with mock.patch.object(cli, "_build_transport", return_value=self.tx), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            words = ["mods", "install", archive, "--game", "Oak Quest", "--install-dir", str(self.game), "--adapter", "generic"]
            self.assertEqual(cli.main(words), 0)
            self.assertNotEqual(cli.main([*words, "--apply"]), 0)
            self.assertIn("Choose where the files go with --folder. Likely folders: Data/mods.", out.getvalue())
            self.assertEqual(self.now(), self.own)
            self.assertEqual(cli.main([*words, "--folder", ".", "--own-folder", "--apply"]), 0, out.getvalue())
        self.assertEqual(self.now(), {**self.own, "Better Maps/a.txt": b"a"})


class SuggestionTests(unittest.TestCase):
    def best(self, folders: list[str], members: list[str], *, marks: dict[str, str] | None = None, **more: Any) -> tuple[Any, ...]:
        look = {"folders": folders, "marks": marks or {}, "used": more.pop("used", [])}
        found = placed.suggest(look, members, game_name="Oak Quest", **more)
        if not found:
            return ()
        top = found[0]
        return top["folder"], placed.end_places(members, name="Mod", folder=top["folder"], own_folder=top["own_folder"])[0]

    def test_the_likeliest_folder_comes_first(self) -> None:
        unreal = ["Engine", "Oak", "Oak/Binaries", "Oak/Binaries/Win64", "Oak/Content", "Oak/Content/Paks"]
        cases = {
            "same folders as the game": (self.best(unreal, ["Content/Paks/a.pak"]), ("Oak", "Oak/Content/Paks/a.pak")),
            "inside a folder named after the mod": (self.best(["Data", "Data/maps"], ["Mod 1.2/Data/x.txt"]), ("", "Data/x.txt")),
            "pak": (self.best(unreal, ["a.pak"], marks={"paks": "Oak/Content/Paks"}), ("Oak/Content/Paks/~mods", "Oak/Content/Paks/~mods/a.pak")),
            "MelonLoader": (self.best(["MelonLoader", "Mods"], ["A.dll"], marks={"melonloader": "MelonLoader"}), ("Mods", "Mods/A.dll")),
            "BepInEx": (self.best(["BepInEx", "BepInEx/core"], ["A.dll"], marks={"bepinex": "BepInEx"}), ("BepInEx/plugins", "BepInEx/plugins/Mod/A.dll")),
            "UE4SS": (
                self.best(unreal, ["Cool/Scripts/main.lua"], marks={"ue4ss": "Oak/Binaries/Win64"}),
                ("Oak/Binaries/Win64/Mods", "Oak/Binaries/Win64/Mods/Cool/Scripts/main.lua"),
            ),
            "known game": (self.best(["bin"], ["modCool/content/x.bundle"], steam_id="292030"), ("Mods", "Mods/modCool/content/x.bundle")),
            "not Mods in Mods": (self.best(["mods"], ["Mods/Cool/a.json"], steam_id=""), ("", "Mods/Cool/a.json")),
            "used before": (self.best(["Data"], ["x.txt"], used=["Data/skins"]), ("Data/skins", "Data/skins/x.txt")),
            "nothing to go by": (self.best(["bin", "Data"], ["x.txt"]), ()),
        }
        for what, (got, wanted) in cases.items():
            with self.subTest(what):
                self.assertEqual(got, wanted)

    def test_what_a_person_should_know_is_said(self) -> None:
        notes = placed.notes_for({"marks": {}}, ["BepInEx/plugins/Cool.dll"], game_name="Oak Quest")
        self.assertRegex(" ".join(notes), r"program files \(Cool\.dll\).*BepInEx is not in this game's folder")
        unity = " ".join(placed.notes_for({"marks": {"unity": ""}}, ["Cool.dll"], game_name="Oak Quest"))
        self.assertIn("made with Unity", unity)
        self.assertNotIn("Unity", " ".join(placed.notes_for({"marks": {"unity": "", "melonloader": "MelonLoader"}}, ["Cool.dll"], game_name="Oak Quest")))
        self.assertEqual(placed.notes_for({"marks": {}}, ["a.png"], game_name="Oak Quest"), [])

    def test_names_stay_the_same_between_versions(self) -> None:
        for file, name in (
            ("Better Maps-1234-1-0-2-1766500000.zip", "Better Maps"), ("Better Maps-1234-1-0-1766500000 (2).zip", "Better Maps"),
            ("Cool-Mod_v2.1.zip", "Cool-Mod_v2.1"), ("123.zip", "123"),
        ):
            self.assertEqual(placed.mod_name_of(file), name)

    def test_the_list_of_known_games_holds_only_folders_inside_a_game(self) -> None:
        self.assertGreater(len(placed.ANTI_CHEAT_STEAM_IDS), 500)
        for number, folder in known_games.MOD_FOLDER_BY_STEAM_ID.items():
            self.assertTrue(number.isdigit())
            self.assertEqual(placed.clean_folder(folder), folder)


if __name__ == "__main__":
    unittest.main()
