"""Automatic backups: shared settings on the handheld, and runs that never touch a save."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion.features import auto_copies, auto_runs, save_picker, saves
from ally_companion.features.auto_backup import DAY, HOUR
from ally_companion.locks import OperationLockedError
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from tests.test_auto_copies import _Case, _photo


class _Handheld:
    """Runs the code for the handheld in a process of its own, with settings in a throwaway folder and a clock to set."""

    def __init__(self, settings: Path) -> None:
        self.settings, self.ahead, self.playing, self.fail_in, self.calls = settings, 0.0, "explorer\n", "", 0

    def run_python(self, code: str, timeout: int = 0) -> CommandResult:
        self.calls += 1
        if self.fail_in and self.fail_in in code:
            return CommandResult(255, "", "Connection closed by remote host")
        clock = f"import time as _t\n_true_time = _t.time\n_t.time = lambda: _true_time() + {self.ahead!r}\n"
        res = subprocess.run(
            [sys.executable, "-I", "-c", clock + code], capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
            env={**os.environ, "ALLY_COMPANION_CONFIG_DIR": str(self.settings)},
        )
        return CommandResult(res.returncode, res.stdout, res.stderr)

    def run_powershell(self, code: str, timeout: int = 0) -> CommandResult:
        return CommandResult(0, self.playing, "")


class _RunCase(_Case):
    def setUp(self) -> None:
        super().setUp()
        self.settings = self.root / "settings"
        self.tx: Any = _Handheld(self.settings)
        self.looked_for: list[Any] = []

        def find(_tx: Any, only: Any = (), **_more: Any) -> dict[str, Any]:
            self.looked_for.append(list(only))
            scan = self.scan()
            return {**scan, "games": [g for g in scan["games"] if not only or g["name"] in only]}

        finder = mock.patch.object(auto_runs, "find_saves", find)
        finder.start()
        self.addCleanup(finder.stop)

    def set(self, **changes: Any) -> dict[str, Any]:
        return auto_runs.change_settings(self.tx, changes, computer="Desk")

    def run_once(self, **more: Any) -> dict[str, Any]:
        return auto_runs.run_due(self.tx, all_saves=self.scan(), **more)

    def states(self, out: dict[str, Any]) -> dict[str, str]:
        return {q["game"]: q["state"] for q in out["queue"]}

    def made(self) -> list[str]:
        return [c["game"] for c in auto_copies.list_copies_here(self.backups)["copies"]]

    def incomplete(self) -> Any:
        """Makes copies that say a file is missing."""
        real = auto_copies.make_copy

        def make(*args: Any, **more: Any) -> Any:
            out = real(*args, **more)
            path = self.backups / out["snapshot_id"] / "snapshot_manifest.json"
            path.write_text(json.dumps({**json.loads(path.read_text()), "skipped_files": [{"path": "x", "reason": "in use"}]}))
            return {**out, "complete": False}

        return make

    def play_on(self, rel: str = "Oak/farm/one.sav") -> None:
        """The person plays, so a save changes. This is the only thing in these tests that may do that."""
        path = self.saves / rel
        path.write_bytes(path.read_bytes() + b"more")
        self.before = _photo(self.saves)


class SettingsTests(_RunCase):
    def test_everything_is_off_until_chosen(self) -> None:
        state = auto_runs.read_state(self.tx)
        self.assertEqual(state["settings"], auto_runs.DEFAULTS)
        self.assertFalse(self.settings.exists())  # reading writes nothing
        self.assertFalse(auto_runs.time_to_look(state, state["clock"], just_opened=True))
        self.assertEqual(self.run_once()["queue"], [])
        self.assertEqual((self.made(), self.looked_for), ([], []))

    def test_two_computers_change_different_things(self) -> None:
        self.set(games=["Oak", "Birch", "Oak"], every="3h")
        state = auto_runs.change_settings(self.tx, {"limit_mb": 500}, computer="Laptop")
        self.assertEqual(
            state["settings"], {**auto_runs.DEFAULTS, "games": ["Birch", "Oak"], "every": "3h", "limit_mb": 500}
        )
        self.assertEqual(state["changed_by"], "Laptop")

    def test_nonsense_is_refused_and_never_turns_something_on(self) -> None:
        for bad in ({"games": "Oak"}, {"games": [1]}, {"games": [""]}, {"every": "minute"}, {"every": []}, {"limit_mb": -1},
                    {"limit_mb": True}, {"limit_mb": 1.5}, {"may_delete": 1}, {"may_delete": "yes"}, {"mods_keep_days": 3},
                    {"path": "C:/"}):
            with self.subTest(bad=bad), self.assertRaises(SafetyViolationError):
                self.set(**bad)
        self.assertFalse(self.settings.exists())
        self.settings.mkdir()
        (self.settings / "auto_backup.json").write_text(json.dumps({"format": 1, "may_delete": "yes", "every": 5, "games": ["Oak"]}))
        self.assertEqual(auto_runs.read_state(self.tx)["settings"], {**auto_runs.DEFAULTS, "games": ["Oak"]})

    def test_a_damaged_file_is_kept_and_one_of_a_newer_version_is_left_alone(self) -> None:
        self.settings.mkdir()
        file = self.settings / "auto_backup.json"
        file.write_text('{"format": 1, "games": ["O')
        self.assertEqual(auto_runs.read_state(self.tx)["settings"], auto_runs.DEFAULTS)
        self.set(every="week")
        self.assertEqual([p.read_text() for p in self.settings.glob("*.damaged-*")], ['{"format": 1, "games": ["O'])
        newer = json.dumps({"format": 2, "games": {"Oak": "new way"}})
        file.write_text(newer)
        with self.assertRaisesRegex(SafetyViolationError, "newer version"):
            self.set(every="day")
        with self.assertRaisesRegex(SafetyViolationError, "newer version"):
            self.run_once()
        self.assertEqual(file.read_text(), newer)


class RunTests(_RunCase):
    def test_only_chosen_games_and_only_when_something_changed(self) -> None:
        self.set(games=["Oak"], every="3h")
        self.assertEqual(self.states(self.run_once()), {"Oak": "done"})
        self.assertEqual(self.looked_for, [["Oak"]])
        self.tx.ahead = 4 * HOUR
        self.assertEqual(self.states(self.run_once()), {"Oak": "nothing"})
        self.play_on()
        self.assertEqual(self.states(self.run_once()), {"Oak": "done"})
        self.assertEqual(self.made(), ["Oak", "Oak"])

    def test_a_change_with_an_older_date_counts(self) -> None:
        self.set(games=["Oak"], every="3h")
        self.run_once()
        self.play_on()
        os.utime(self.saves / "Oak" / "farm" / "one.sav", (1_000_000_000, 1_000_000_000))
        self.before = _photo(self.saves)
        self.tx.ahead = 4 * HOUR
        self.assertEqual(self.states(self.run_once()), {"Oak": "done"})

    def test_a_change_waits_until_its_time(self) -> None:
        self.set(games=["Oak"], every="day")
        self.run_once()
        self.play_on()
        self.tx.ahead = 5 * HOUR
        self.assertEqual(self.states(self.run_once()), {"Oak": "later"})

    def test_when_to_look(self) -> None:
        def state(every: str, looked: float, done: tuple[str, ...] = ("Oak",), asked: tuple[str, ...] = ()) -> dict[str, Any]:
            known = {"games": {g: {"at": 1} for g in done}, "looked": looked, "asked": list(asked)}
            return {"settings": {"games": ["Oak"], "every": every}, "done": known, "problem": ""}

        now = 1_800_000_000
        for every, ago, opened, want in (
            ("3h", 2 * HOUR, False, False), ("3h", 3 * HOUR, False, True), ("day", 23 * HOUR, True, False), ("week", 8 * DAY, False, True),
            ("open", 9 * DAY, False, False), ("open", 60, True, True), ("day", -5 * DAY, False, True),  # looked "in the future"
        ):
            with self.subTest(every=every, ago=ago):
                self.assertEqual(auto_runs.time_to_look(state(every, now - ago), now, just_opened=opened), want)
        self.assertTrue(auto_runs.time_to_look(state("week", now - 60, ()), now))  # chosen since then
        self.assertFalse(auto_runs.time_to_look(state("day", now - 60, (), ("Oak",)), now))  # looked for a minute ago, without success
        self.assertFalse(auto_runs.time_to_look({**state("3h", 0), "problem": "newer"}, now))

    def test_nothing_happens_while_a_game_runs(self) -> None:
        self.set(games=["Oak", "Birch"])
        self.tx.playing = "explorer,stardew valley\ngame:Stardew Valley"
        out = self.run_once()
        self.assertEqual((set(self.states(out).values()), out["playing"], self.made(), self.looked_for), ({"later"}, True, [], []))
        with mock.patch.object(self.tx, "run_powershell", return_value=CommandResult(1, "", "no")), self.assertRaises(SafetyViolationError):
            self.run_once()
        self.assertEqual(self.made(), [])

    def test_the_other_computer_was_quicker(self) -> None:
        self.set(games=["Oak"])

        @contextlib.contextmanager
        def lock() -> Iterator[None]:
            if not self.made():
                self.run_once()  # the other computer, while this one waited
            yield

        self.assertEqual(self.states(self.run_once(lock=lock)), {"Oak": "nothing"})
        self.assertEqual(self.made(), ["Oak"])

    def test_one_that_fails_does_not_stop_the_next(self) -> None:
        self.set(games=["Birch", "Gone", "Oak"])
        real = auto_copies.make_copy

        def make(tx: Any, scan: Any, game: str, **more: Any) -> Any:
            if game == "Birch":
                raise SafetyViolationError("Not enough free space")
            return real(tx, scan, game, **more)

        seen: list[Any] = []
        with mock.patch.object(auto_copies, "make_copy", make):
            out = self.run_once(tell=seen.append)
        self.assertEqual(self.states(out), {"Birch": "failed", "Gone": "missing", "Oak": "done"})
        self.assertEqual((out["ok"], out["queue"][0]["why"]), (False, "Not enough free space"))
        self.assertEqual({q["state"] for q in seen[0]}, {"waiting"})
        self.assertNotIn("Birch", auto_runs.read_state(self.tx)["done"]["games"])

    def test_a_lost_connection_leaves_no_claim(self) -> None:
        self.set(games=["Oak", "Birch"])
        self.tx.fail_in = "import"  # everything from here on
        real_find = auto_runs.find_saves
        with mock.patch.object(auto_runs, "read_state", side_effect=[auto_runs._state({"settings": {"games": ["Birch", "Oak"]}, "clock": time.time()}),
                                                                   SafetyViolationError("gone"), SafetyViolationError("gone")]), \
             mock.patch.object(auto_copies, "list_copies", return_value={"copies": []}), mock.patch.object(auto_runs, "find_saves", real_find):
            self.assertEqual(self.states(self.run_once()), {"Birch": "failed", "Oak": "later"})
        self.tx.fail_in = ""
        self.assertEqual((self.made(), auto_runs.read_state(self.tx)["done"]["games"]), ([], {}))

    def test_a_busy_handheld_is_not_a_failure(self) -> None:
        self.set(games=["Oak"])
        out = self.run_once(lock=mock.Mock(side_effect=OperationLockedError("Another task is still running")))
        self.assertEqual((self.states(out), out["ok"], out["cleanup"], self.made()), ({"Oak": "later"}, True, None, []))

    def test_nothing_is_removed_without_the_full_list_of_saves(self) -> None:
        self.set(games=["Oak"], may_delete=True)
        with mock.patch.object(auto_runs, "clean_up") as clean:
            auto_runs.run_due(self.tx, all_saves=None)
        clean.assert_not_called()

    def test_a_backup_with_a_file_missing_is_tried_again(self) -> None:
        self.set(games=["Oak"], every="3h")
        with mock.patch.object(auto_copies, "make_copy", self.incomplete()):
            self.assertEqual(self.states(self.run_once()), {"Oak": "failed"})
        self.tx.ahead = 4 * HOUR
        self.assertEqual(self.states(self.run_once()), {"Oak": "done"})  # although no save has changed

    def test_games_that_always_fail_do_not_keep_the_others_waiting(self) -> None:
        self.set(games=["Alder", "Birch", "Oak"], every="day")
        real = auto_copies.make_copy

        def make(tx: Any, scan: Any, game: str, **more: Any) -> Any:
            if game != "Oak":
                raise (auto_copies.CannotCopyError if game == "Alder" else SafetyViolationError)("no")
            return real(tx, scan, game, **more)

        path = self.saves / "Alder" / "a.sav"
        path.parent.mkdir()
        path.write_bytes(b"a")
        self.before = _photo(self.saves)
        with mock.patch.object(auto_copies, "make_copy", make):
            self.assertEqual(self.states(self.run_once()), {"Alder": "failed", "Birch": "failed", "Oak": "done"})

    def test_what_failed_is_tried_again_after_an_hour_and_not_after_a_week(self) -> None:
        self.set(games=["Oak"], every="week")
        self.assertTrue(self.run_once(lock=mock.Mock(side_effect=OperationLockedError("busy")))["again"])
        state = auto_runs.read_state(self.tx)
        self.assertFalse(auto_runs.time_to_look(state, state["clock"] + HOUR / 2))
        self.assertTrue(auto_runs.time_to_look(state, state["clock"] + HOUR + 60))
        self.assertFalse(self.run_once()["again"])
        state = auto_runs.read_state(self.tx)
        self.assertFalse(auto_runs.time_to_look(state, state["clock"] + 6 * DAY))

    def test_a_backup_that_is_gone_does_not_count(self) -> None:
        self.set(games=["Oak"], every="day")
        self.run_once()
        for path in self.backups.iterdir():
            shutil.rmtree(path)
        self.assertEqual(self.states(self.run_once()), {"Oak": "done"})
        self.assertEqual(self.made(), ["Oak"])

    def test_the_older_backup_that_is_left_does_not_hide_a_change(self) -> None:
        self.set(games=["Oak"], every="day")
        self.run_once()
        self.play_on()
        self.tx.ahead = 2 * DAY
        self.run_once()
        newest = max(self.backups.iterdir(), key=lambda p: json.loads((p / "snapshot_manifest.json").read_text())["at"])
        shutil.rmtree(newest)
        self.assertEqual(self.states(self.run_once()), {"Oak": "done"})

    def test_a_file_that_is_always_in_use_fills_no_drive(self) -> None:
        self.set(games=["Oak"], every="day")
        code = auto_copies.copy_code
        blocked = "size, digest = _copy_stable(src,"
        with mock.patch.object(auto_copies, "copy_code", lambda *a: code(*a).replace(
            blocked, 'if src.endswith("two.sav"): raise OSError("in use")\n                ' + blocked
        )):
            first = self.run_once()
            self.assertEqual((self.states(first), first["again"]), ({"Oak": "failed"}, True), first)
            self.assertEqual(len(self.made()), 1)
            for day in range(1, 5):
                self.tx.ahead = day * DAY
                out = self.run_once()
                self.assertEqual((self.states(out), out["again"], len(self.made())), ({"Oak": "failed"}, False, 1))
        self.assertEqual(self.states(self.run_once()), {"Oak": "done"})  # the file is free again

    def test_an_hour_later_it_works_although_the_last_good_one_is_young(self) -> None:
        self.set(games=["Oak"], every="week")
        self.run_once()
        self.play_on()
        self.tx.ahead = 7 * DAY + 60
        with mock.patch.object(auto_copies, "make_copy", self.incomplete()):
            self.assertTrue(self.run_once()["again"])
        self.tx.ahead += HOUR + 60
        state = auto_runs.read_state(self.tx)
        self.assertTrue(auto_runs.time_to_look(state, state["clock"]))
        self.assertEqual(self.states(self.run_once()), {"Oak": "done"})

    def test_a_game_started_during_the_search_stops_the_rest(self) -> None:
        self.set(games=["Birch", "Oak"])
        answers = iter([False, False, True])
        with mock.patch.object(auto_runs, "_is_playing", lambda _tx: next(answers)):
            out = self.run_once()
        self.assertEqual((self.states(out), out["playing"], out["again"]), ({"Birch": "done", "Oak": "later"}, True, True))
        self.assertEqual(self.made(), ["Birch"])

    def test_a_game_taken_off_the_list_during_the_run_is_left_out(self) -> None:
        self.set(games=["Birch", "Oak"])

        def tell(queue: list[dict[str, Any]]) -> None:
            if queue[0]["state"] == "done" and queue[1]["state"] == "waiting":
                self.set(games=["Birch"])

        self.assertEqual(self.states(self.run_once(tell=tell)), {"Birch": "done", "Oak": "nothing"})

    def test_the_registry_part_is_named_and_the_backup_not_called_the_only_one_needed(self) -> None:
        self.set(games=["Oak"])
        scan = self.scan()
        for game in scan["games"]:
            game["registry"] = True
        with mock.patch.object(auto_runs, "find_saves", lambda *_a, **_k: scan):
            [entry] = self.run_once()["queue"]
        self.assertEqual(entry["state"], "done")
        self.assertIn("registry", entry["why"])
        [name] = [p.name for p in self.backups.iterdir()]
        with mock.patch.object(saves, "discover_environment", lambda *_a, **_k: mock.Mock(backup_root="x")), mock.patch.object(
            saves, "_saves_backup_dir", lambda _r: str(self.backups)
        ):
            [snap] = saves.list_save_snapshots(self.tx)["snapshots"]
        self.assertEqual((snap["snapshot_id"], set(snap["incomplete"]), snap["registry_left_out"]), (name, {"Oak"}, True))

    def test_emulator_saves(self) -> None:
        folder = self.root / "Emulation" / "saves"
        (folder / "gba").mkdir(parents=True)
        (folder / "gba" / "one.srm").write_bytes(b"srm" * 9)

        def scan(*_a: Any, **_k: Any) -> dict[str, Any]:
            st = (folder / "gba" / "one.srm").stat()
            rows = [[(folder / "gba" / "one.srm").as_posix(), st.st_size, int(st.st_mtime)]]
            return save_picker.build_save_list({"emulators": rows, "emulator_folders": [folder.as_posix()]})

        name = save_picker.EMULATOR_ENTRY
        self.set(games=[name], every="3h")
        with mock.patch.object(auto_runs, "find_saves", scan):
            self.assertEqual(self.states(self.run_once()), {name: "done"})
            self.assertEqual([p.read_bytes() for p in self.backups.rglob("*.srm")], [b"srm" * 9])
            self.tx.ahead = 4 * HOUR
            self.assertEqual(self.states(self.run_once()), {name: "nothing"})
            (folder / "gba" / "one.srm").write_bytes(b"new" * 9)
            os.utime(folder / "gba" / "one.srm", (1_600_000_000, 1_600_000_000))
            self.assertEqual(self.states(self.run_once()), {name: "done"})
            linked = {**scan(), "games": [{**scan()["games"][0], "left_out": ["C:/Emulation/saves/retroarch"]}]}
        with mock.patch.object(auto_runs, "find_saves", lambda *_a, **_k: linked):
            [entry] = self.run_once(only=[name])["queue"]
            self.assertIn("links to other folders: retroarch", entry["why"])
        self.assertIn(folder.as_posix(), auto_copies.save_folders(scan()))
        self.assertNotIn("paths", json.dumps(save_picker.for_display(scan())))

    def test_strange_notes_do_no_harm(self) -> None:
        self.set(games=["Oak"])
        (self.settings / "auto_backup_done.json").write_text(json.dumps({
            "format": 1, "looked": "soon", "seen": [1], "asked": "Oak", "removed": {"a": 1}, "games": ["Oak"],
        }))
        state = auto_runs.read_state(self.tx)
        self.assertEqual(state["done"], {"games": {}, "looked": 0.0, "seen": 0.0, "asked": [], "removed": []})
        self.assertTrue(auto_runs.time_to_look(state, state["clock"]))
        self.assertEqual(self.states(self.run_once()), {"Oak": "done"})

    def test_skip_and_back_up_now(self) -> None:
        self.set(games=["Oak", "Birch"])
        self.assertEqual(self.states(self.run_once(skipped=lambda g: g == "Oak")), {"Oak": "skipped", "Birch": "done"})
        self.assertEqual(self.states(self.run_once(only=["Birch"])), {"Birch": "done"})  # asked for, so also when not due

    def test_dates_come_from_the_handhelds_clock(self) -> None:
        self.set(games=["Oak"])
        self.tx.ahead = 3 * HOUR
        self.run_once()
        [copy] = auto_copies.list_copies_here(self.backups)["copies"]
        self.assertAlmostEqual(copy["at"], time.time() + 3 * HOUR, delta=30)


class CleanupTests(_RunCase):
    def fill(self) -> list[str]:
        """Four copies of Oak, one a day, each a few hundred bytes."""
        now = int(time.time())
        return [self.copy(at=now - days * DAY) for days in (4, 3, 2, 1)]

    def names(self) -> list[str]:
        return sorted(p.name for p in self.backups.iterdir())

    def clean(self, limit: int, **more: Any) -> dict[str, Any]:
        """``limit`` in bytes, because made-up saves are small."""
        state = auto_runs.read_state(self.tx)
        with mock.patch.object(auto_runs, "plan_cleanup", lambda c, **k: real_plan(c, **{**k, "limit_bytes": limit})):
            return auto_runs.clean_up(self.tx, state, [self.scan()], **more)

    def test_too_much_only_warns_until_deleting_is_turned_on(self) -> None:
        copies = self.fill()
        self.set(games=["Oak"], limit_mb=1)
        out = self.clean(1)
        self.assertEqual((out["over_limit"], out["removed"], self.names()), (True, [], sorted(copies)))
        self.assertEqual(out["could_delete"], copies[:3])

    def test_the_preview_never_removes(self) -> None:
        copies = self.fill()
        self.set(may_delete=True)
        self.assertEqual(self.clean(1, preview=True)["could_delete"], copies[:3])
        self.assertEqual(self.names(), sorted(copies))

    def test_the_oldest_go_and_the_newest_stays(self) -> None:
        copies = self.fill()
        self.set(may_delete=True)
        self.assertEqual(self.clean(1)["removed"], copies[:3])
        self.assertEqual(self.names(), copies[3:])

    def test_a_wrong_clock_removes_nothing(self) -> None:
        copies = self.fill()
        self.set(may_delete=True)
        self.tx.ahead = 3 * DAY
        out = self.clean(1)
        self.assertIn("clocks", out["note"])
        self.assertEqual(self.names(), sorted(copies))

    def test_turning_it_off_during_a_run_counts(self) -> None:
        copies = self.fill()
        self.set(games=["Oak"], may_delete=True)

        def tell(queue: list[dict[str, Any]]) -> None:
            if queue[0]["state"] == "done":
                self.set(may_delete=False)

        with mock.patch.object(auto_runs, "plan_cleanup", lambda c, **k: real_plan(c, **{**k, "limit_bytes": 1})):
            out = self.run_once(tell=tell)
        self.assertEqual((out["cleanup"]["could_delete"], out["cleanup"]["removed"]), (copies, []))
        self.assertEqual(len(self.names()), 5)

    def test_what_was_removed_is_noted_so_that_it_does_not_come_back(self) -> None:
        copies = self.fill()
        self.set(games=["Oak"], may_delete=True)
        with mock.patch.object(auto_runs, "plan_cleanup", lambda c, **k: real_plan(c, **{**k, "limit_bytes": 1})):
            self.run_once()
        self.assertEqual(auto_runs.read_state(self.tx)["done"]["removed"], copies)

    def test_a_clean_up_that_fails_does_not_spoil_the_backups(self) -> None:
        self.set(games=["Oak"])
        with mock.patch.object(auto_runs, "clean_up", side_effect=SafetyViolationError("The list could not be read.")):
            out = self.run_once()
        self.assertEqual((self.states(out), out["ok"], out["cleanup_problem"]), ({"Oak": "done"}, True, "The list could not be read."))

    def test_a_clock_that_was_set_back_still_counts_after_the_run_wrote_its_notes(self) -> None:
        copies = self.fill()
        self.set(games=["Oak"], may_delete=True)
        self.settings.joinpath("auto_backup_done.json").write_text(json.dumps({"format": 1, "seen": time.time() + 5 * HOUR}))
        with mock.patch.object(auto_runs, "plan_cleanup", lambda c, **k: real_plan(c, **{**k, "limit_bytes": 1})):
            out = self.run_once()
        self.assertIn("set back", out["cleanup"]["note"])
        self.assertLessEqual(set(copies), set(self.names()))

    def test_a_run_cleans_up_only_after_it_worked(self) -> None:
        self.set(games=["Oak"], may_delete=True)
        with mock.patch.object(auto_runs, "clean_up", return_value={"removed": []}) as clean:
            self.tx.fail_in = "folders_in"
            self.run_once()
            clean.assert_not_called()
            self.tx.fail_in = ""
            self.run_once()
            clean.assert_called_once()


class ModsTests(_RunCase):
    def test_a_backup_before_mods_change(self) -> None:
        mods = [{"name": "Map", "version": "1", "on": True}]
        made = auto_runs.back_up_before_mods(self.tx, "Oak", keep_days=0, mods=mods)
        [copy] = auto_copies.list_copies(self.tx)["copies"]
        self.assertEqual((copy["snapshot_id"], copy["reason"], copy["forever"], copy["mods"]), (made["snapshot_id"], "mods", True, mods))

    def test_a_backup_with_a_file_missing_does_not_count(self) -> None:
        real = auto_copies.make_copy
        with (
            mock.patch.object(auto_copies, "make_copy", lambda *a, **k: {**real(*a, **k), "complete": False}),
            self.assertRaisesRegex(SafetyViolationError, "in use"),
        ):
            auto_runs.back_up_before_mods(self.tx, "Oak", keep_days=7, mods=None)

    def test_the_same_saves_are_not_backed_up_twice(self) -> None:
        first = auto_runs.back_up_before_mods(self.tx, "Oak", keep_days=7, mods=None)
        again = auto_runs.back_up_before_mods(self.tx, "Oak", keep_days=7, mods=None)
        self.assertEqual((again["snapshot_id"], again["same_as_before"]), (first["snapshot_id"], True))
        self.play_on()
        auto_runs.back_up_before_mods(self.tx, "Oak", keep_days=7, mods=None)
        self.assertEqual(self.made(), ["Oak", "Oak"])

    def test_an_older_backup_is_used_only_if_it_stays_long_enough(self) -> None:
        auto_runs.back_up_before_mods(self.tx, "Oak", keep_days=7, mods=None)
        self.tx.ahead = 6 * DAY
        made = auto_runs.back_up_before_mods(self.tx, "Oak", keep_days=7, mods=None)
        self.assertNotIn("same_as_before", made)
        self.assertAlmostEqual(auto_copies.list_copies(self.tx)["copies"][-1]["keep_until"], time.time() + 13 * DAY, delta=60)
        self.assertNotIn("same_as_before", auto_runs.back_up_before_mods(self.tx, "Oak", keep_days=0, mods=None))
        self.assertTrue(auto_runs.back_up_before_mods(self.tx, "Oak", keep_days=30, mods=None)["same_as_before"])  # kept forever

    def test_the_name_in_the_store_can_differ_a_little(self) -> None:
        made = auto_runs.back_up_before_mods(self.tx, "OAK™", keep_days=7, mods=None, known_names=["Birch", "Oak"])
        self.assertEqual((made["game"], self.looked_for), ("Oak", [["Oak"]]))

    def test_the_check_before_a_change_asks_the_handheld_each_time(self) -> None:
        self.assertIsNone(auto_runs.before_mods(self.tx, "Oak"))
        auto_runs.change_settings(self.tx, {"before_mods": True}, computer="Laptop")
        self.assertEqual(auto_runs.before_mods(self.tx, "Oak")["game"], "Oak")
        self.tx.playing = "game:Oak"
        with self.assertRaisesRegex(SafetyViolationError, "running"):
            auto_runs.before_mods(self.tx, "Oak")
        for text in ('{"format": 1, "bef', '{"format": 9}'):
            (self.settings / "auto_backup.json").write_text(text)
            with self.subTest(text=text), self.assertRaises(SafetyViolationError):  # off cannot be told from on here
                auto_runs.before_mods(self.tx, "Oak")

    def test_a_game_without_any_save_yet_can_get_mods(self) -> None:
        self.set(before_mods=True)
        nothing = {"engine": "ludusavi", "games": [], "unknown": []}
        with mock.patch.object(auto_runs, "find_saves", lambda *_a, **_k: nothing):
            self.assertIsNone(auto_runs.before_mods(self.tx, "Maple"))
        for scan in ({**nothing, "unknown": ["Maple"]}, {**nothing, "engine": "native_folders"}):
            with mock.patch.object(auto_runs, "find_saves", lambda *_a, scan=scan, **_k: scan), self.assertRaises(SafetyViolationError):
                auto_runs.before_mods(self.tx, "Maple")

    def test_no_saves_is_said_and_not_passed_over(self) -> None:
        with self.assertRaisesRegex(SafetyViolationError, "nothing was backed up"):
            auto_runs.back_up_before_mods(self.tx, "Maple", keep_days=7, mods=None)

    def test_which_mods_are_different_now(self) -> None:
        then = [{"name": "A", "version": "1", "on": True}, {"name": "B", "version": "1", "on": True}, {"name": "C", "on": False}]
        now = [{"name": "A", "version": "2", "on": True}, {"name": "B", "version": "1", "on": False}, {"name": "D", "on": True}]
        self.assertEqual(auto_runs.changed_mods(then, now), {"missing": ["B"], "added": ["D"], "other_version": ["A"]})
        self.assertEqual(auto_runs.changed_mods(then, then), {"missing": [], "added": [], "other_version": []})
        self.assertIsNone(auto_runs.changed_mods(None, now))
        self.assertIsNone(auto_runs.changed_mods(then, None))


class QuickLookTests(_Case):
    def test_only_the_named_games_are_asked_for(self) -> None:
        """A program that stands in for Ludusavi writes down what it was asked."""
        asked = self.root / "asked.json"
        tool = self.root / "tool.py"
        tool.write_text(f"import json, sys\njson.dump(sys.argv[1:], open({str(asked)!r}, 'w'))\nprint('{{\"games\": {{}}}}')\n")
        find = "def _find_ludusavi():\n    return sys.executable\n"
        code = save_picker._SCAN_SNIPPET.replace("[ludusavi,", f"[ludusavi, {str(tool)!r},")
        with (
            mock.patch.object(save_picker, "FIND_LUDUSAVI_SNIPPET", "import sys\n" + find), mock.patch.object(save_picker, "_SCAN_SNIPPET", code),
            mock.patch.object(save_picker, "discover_environment", lambda *_a, **_k: mock.Mock(emulation_roots=[])),
        ):
            for only, want in ((["Oak", "--force", save_picker.EMULATOR_ENTRY], ["--", "Oak", "--force"]), ([], [])):
                save_picker.find_saves(self.tx, only=only)
                self.assertEqual(json.loads(asked.read_text()), ["backup", "--preview", "--api", *want])

    def ludusavi(self, body: str, only: list[str], roots: list[str] | None = None) -> dict[str, Any]:
        """``body`` stands in for Ludusavi and knows the names it was asked for as ``names``."""
        tool = self.root / "tool.py"
        tool.write_text("import json, sys\nnames = sys.argv[5:]\n" + body)
        code = save_picker._SCAN_SNIPPET.replace("[ludusavi,", f"[ludusavi, {str(tool)!r},")
        with (
            mock.patch.object(save_picker, "FIND_LUDUSAVI_SNIPPET", "import sys\ndef _find_ludusavi():\n    return sys.executable\n"),
            mock.patch.object(save_picker, "_SCAN_SNIPPET", code),
            mock.patch.object(save_picker, "discover_environment", lambda *_a, **_k: mock.Mock(emulation_roots=roots or [])),
        ):
            return save_picker.find_saves(self.tx, only=only)

    def test_one_name_that_is_not_known_does_not_hide_the_others(self) -> None:
        save = (self.saves / "Oak" / "farm" / "one.sav").as_posix()
        body = (
            "bad = [n for n in names if n != 'Oak']\n"
            "if bad:\n    print(json.dumps({'errors': {'unknownGames': bad}, 'games': {}}))\n    sys.exit(1)\n"
            f"print(json.dumps({{'games': {{'Oak': {{'decision': 'Processed', 'files': {{{save!r}: {{}}}}}}}}}}))\n"
        )
        out = self.ludusavi(body, ["Old Name", "Oak"])
        self.assertEqual(([g["name"] for g in out["games"]], out["unknown"]), (["Oak"], ["Old Name"]))
        self.assertEqual(self.ludusavi(body, ["Old Name"])["games"], [])

    def test_linked_emulator_folders_are_named(self) -> None:
        root = self.root / "Emulation"
        (root / "saves" / "gba").mkdir(parents=True)
        (root / "saves" / "gba" / "a.srm").write_bytes(b"a")
        try:
            (root / "saves" / "retroarch").symlink_to(self.saves, target_is_directory=True)
        except OSError:
            self.skipTest("no links here")
        [entry] = self.ludusavi("print('{\"games\": {}}')\n", [], [str(root)])["games"]
        self.assertEqual(([Path(p).name for p in entry["paths"]], [Path(p).name for p in entry["left_out"]]), (["a.srm"], ["retroarch"]))

    def test_an_error_is_not_taken_for_no_saves(self) -> None:
        with self.assertRaisesRegex(SafetyViolationError, "code 1"):
            self.ludusavi("print('{\"games\": {}}')\nsys.exit(1)\n", ["Oak"])


real_plan = auto_runs.plan_cleanup
