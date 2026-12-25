"""The play time helper with a made-up clock and made-up programs, and turning it on and off on a stand-in handheld."""

from __future__ import annotations

import builtins
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

from ally_companion.features import playtime_tracker as tracker
from ally_companion.locks import OperationLockedError
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult

HOUR = 3600
NIGHT = 8 * HOUR
CELESTE = {"name": "Celeste", "folder": r"D:\SteamLibrary\steamapps\common\Celeste", "store": "steam", "store_id": "504230"}
HADES = {"name": "Hades", "folder": r"C:\Program Files\Epic Games\Hades", "store": "epic", "store_id": "Min"}


class PowerCut(BaseException):
    """Ends the helper on the spot. Not an Exception, so nothing in the helper can catch it."""


def load_helper() -> dict[str, Any]:
    helper: dict[str, Any] = {"__name__": "ally_playtime"}
    exec(compile(tracker.HELPER_SOURCE, "helper.py", "exec"), helper)  # noqa: S102 - our own code, as the handheld runs it
    return helper


class World:
    """A handheld whose time only passes when a test says so."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.wall, self.awake, self.up, self.offset = 1_790_000_000.0, 5000.0, 9000.0, 120
        self.programs: dict[int, dict[str, Any]] = {}
        self.next_pid = 100
        self.helper = load_helper()
        self.tracker: Any = None
        self.games([CELESTE, HADES])

    def games(self, entries: list[dict[str, str]]) -> None:
        (self.folder / "games.json").write_text(json.dumps({"format": 1, "games": entries}), encoding="utf-8")

    def clocks(self) -> dict[str, float]:
        return {"wall": self.wall, "awake": self.awake, "up": self.up, "offset": self.offset}

    def processes(self) -> list[tuple[int, str, int, float]]:
        return [(pid, p["path"], p["created"], p["cpu"]) for pid, p in self.programs.items()]

    def start(self) -> None:
        self.tracker = self.helper["Tracker"](str(self.folder), self.clocks, self.processes)
        self.tracker.start()

    def open(self, game: dict[str, str], exe: str = "Game.exe", *, busy: bool = True) -> int:
        self.next_pid += 1
        self.programs[self.next_pid] = {"path": f"{game['folder']}\\{exe}", "created": int(self.wall), "cpu": 1.0, "busy": busy}
        return self.next_pid

    def close(self, pid: int) -> None:
        del self.programs[pid]

    def pass_time(self, seconds: float) -> None:
        self.wall += seconds
        self.awake += seconds
        self.up += seconds
        for program in self.programs.values():
            program["cpu"] += seconds * 0.4 * program["busy"]

    def run(self, seconds: float) -> None:
        """Let time pass with a look every 30 seconds, or as rarely as the helper does it while a game runs."""
        while seconds > 0:
            pause = min(self.tracker.pause(), seconds)
            self.pass_time(pause)
            seconds -= pause
            self.tracker.look()

    def sleep(self, seconds: float, *, awake_clock_goes_on: bool = False) -> None:
        self.wall += seconds
        self.up += seconds
        self.awake += seconds if awake_clock_goes_on else 0

    def restart_windows(self, off: float = 60) -> None:
        self.wall += off
        self.awake = self.up = 40.0
        self.programs.clear()

    def lines(self) -> list[bytes]:
        path = self.folder / "sessions.jsonl"
        return path.read_bytes().split(b"\n") if path.exists() else []

    def sessions(self) -> list[dict[str, Any]]:
        found = []
        for line in self.lines():
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if "id" in entry:
                found.append(entry)
        return found

    def state(self) -> dict[str, Any]:
        return json.loads((self.folder / "state.json").read_bytes())


class WorldTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.world = World(self.folder)

    def only(self) -> dict[str, Any]:
        sessions = self.world.sessions()
        self.assertEqual(len(sessions), 1, sessions)
        return sessions[0]


class FindingGamesTests(WorldTestCase):
    def _game(self, path: str) -> str:
        found = self.world.helper["game_of"](path, self.world.helper["games_by_folder"]([CELESTE, HADES]))
        return found["game"] if found else ""

    def test_programs_are_matched_by_their_folder(self) -> None:
        for path, game in (
            (r"D:\SteamLibrary\steamapps\common\Celeste\Celeste.exe", "Celeste"),
            (r"d:\steamlibrary\STEAMAPPS\common\celeste\bin\x64\game.exe", "Celeste"),
            (r"\\?\D:\SteamLibrary\steamapps\common\Celeste\Celeste.exe", "Celeste"),
            (r"C:\Program Files\Epic Games\Hades\x64\Hades.exe", "Hades"),
            (r"D:\SteamLibrary\steamapps\common\Celeste 2\Celeste.exe", ""),
            (r"D:\SteamLibrary\steamapps\common\CelesteMods.exe", ""),
            (r"C:\Windows\explorer.exe", ""),
            ("", ""),
        ):
            self.assertEqual(self._game(path), game, path)

    def test_helpers_of_games_are_not_games(self) -> None:
        base = CELESTE["folder"]
        for name in (
            "CelesteLauncher.exe", "Launcher.exe", "UnityCrashHandler64.exe", "CrashReportClient.exe", "crashpad_handler.exe",
            "setup.exe", "game_setup.exe", "unins000.exe", "vc_redist.x64.exe", "EasyAntiCheat_EOS.exe", "start_protected_game.exe",
            "GameOverlayUI.exe", "EOSOverlayRenderer-Win64-Shipping.exe", "steamwebhelper.exe", "UbisoftGameUpdater.exe",
            "wallpaper64.exe", "gamelaunchhelper.exe", r"_CommonRedist\DirectX\anything.exe",
        ):
            self.assertEqual(self._game(f"{base}\\{name}"), "", name)
        for name in ("CrashBandicoot4.exe", "Dispatcher.exe", "Stray-Win64-Shipping.exe"):
            self.assertEqual(self._game(f"{base}\\{name}"), "Celeste", name)

    def test_a_list_entry_that_is_far_too_broad_is_left_out(self) -> None:
        folders = self.world.helper["games_by_folder"]
        for folder in ("C:\\", "C:\\Windows", r"C:\Program Files", "D:\\Games\\", "", None):
            self.assertEqual(folders([{**CELESTE, "folder": folder}, "x", {}]), {}, folder)

    def test_the_list_is_read_again_when_it_changes_and_a_damaged_one_changes_nothing(self) -> None:
        world = self.world
        balatro = {"name": "Balatro", "folder": r"C:\XboxGames\Balatro", "store": "xbox", "store_id": "Balatro"}
        world.start()
        world.open(balatro)
        world.run(300)
        self.assertEqual(world.tracker.state["open"], {})
        world.games([CELESTE, balatro])
        world.run(300)
        self.assertIn("xbox:Balatro", world.tracker.state["open"])
        for broken in ("{half", '{"format": 99, "games": []}', '{"format": 1}', "[]"):
            (self.folder / "games.json").write_text(broken, encoding="utf-8")
            world.run(60)
            self.assertIn("xbox:Balatro", world.tracker.state["open"], broken)


class CountingTests(WorldTestCase):
    def _play(self, seconds: float = HOUR) -> int:
        self.world.start()
        pid = self.world.open(CELESTE)
        self.world.run(seconds)
        return pid

    def _stop(self, pid: int) -> None:
        self.world.close(pid)
        self.world.run(600)

    def test_an_hour_of_play_is_one_session(self) -> None:
        began = self.world.wall
        self._stop(self._play())
        session = self.only()
        self.assertEqual(
            {k: session[k] for k in ("game", "store", "store_id", "source", "utc_offset")},
            {"game": "Celeste", "store": "steam", "store_id": "504230", "source": "tracker", "utc_offset": 120},
        )
        self.assertEqual(list(session), ["id", "game", "store", "store_id", "start", "end", "seconds", "source", "utc_offset"])
        self.assertEqual((session["start"], session["end"], session["seconds"]), (began + 30, began + HOUR, HOUR - 30))

    def test_sleeping_for_hours_in_a_game_does_not_count(self) -> None:
        for goes_on in (False, True):  # both ways in which Windows may keep its clock during Modern Standby
            with self.subTest(goes_on=goes_on), tempfile.TemporaryDirectory() as folder:
                self.world = World(Path(folder))
                pid = self._play(HOUR)
                self.world.sleep(NIGHT, awake_clock_goes_on=goes_on)
                self.world.run(HOUR)
                self._stop(pid)
                sessions = self.world.sessions()
                self.assertEqual(len(sessions), 2)
                self.assertLessEqual(sum(s["seconds"] for s in sessions), 2 * HOUR)
                self.assertGreaterEqual(sum(s["seconds"] for s in sessions), 2 * HOUR - 120)
                self.assertGreater(sessions[1]["start"] - sessions[0]["end"], NIGHT - 60)

    def test_a_short_sleep_pauses_the_session(self) -> None:
        pid = self._play(HOUR)
        self.world.sleep(200)
        self.world.run(HOUR)
        self._stop(pid)
        session = self.only()
        self.assertLessEqual(session["seconds"], 2 * HOUR)
        self.assertEqual(session["end"] - session["start"], session["seconds"] + 200)

    def test_modern_standby_with_short_wakes_adds_nothing(self) -> None:
        for goes_on in (False, True):
            with self.subTest(goes_on=goes_on), tempfile.TemporaryDirectory() as folder:
                self.world = World(Path(folder))
                pid = self._play(HOUR)
                self.world.programs[pid]["busy"] = False  # Windows holds the game, also while it wakes for its mail
                for _ in range(48):
                    self.world.sleep(560, awake_clock_goes_on=goes_on)
                    self.world.run(180)
                self.world.programs[pid]["busy"] = True
                self.world.run(HOUR)
                self._stop(pid)
                total = sum(s["seconds"] for s in self.world.sessions())
                self.assertLessEqual(total, 2 * HOUR)
                self.assertGreaterEqual(total, 2 * HOUR - 120)

    def test_hibernation_and_a_restart_end_the_session(self) -> None:
        pid = self._play(HOUR)
        self.world.sleep(3 * 24 * HOUR)
        self.world.run(30)
        self.assertLessEqual(self.only()["seconds"], HOUR)
        self._stop(pid)
        self.world.open(CELESTE)
        self.world.run(HOUR)
        self.world.restart_windows(off=5)  # so fast that only the clocks that begin at zero tell
        self.world.open(CELESTE)
        self.world.start()
        self.world.run(300)
        self.assertEqual(len(self.world.sessions()), 2)
        self.assertGreaterEqual(self.world.sessions()[1]["seconds"], HOUR - 90)

    def test_a_restart_after_a_very_short_run_is_noticed_too(self) -> None:
        self.world.awake = self.world.up = 5.0
        self.world.start()
        self.world.open(CELESTE)
        self.world.run(120)
        self.world.tracker.look()
        self.helper_saves()
        self.world.wall += NIGHT
        self.world.awake = self.world.up = 150.0  # a little further than before the restart
        self.world.start()
        self.world.run(30)
        self.assertEqual(len(self.world.sessions()), 1)
        self.assertLessEqual(self.only()["seconds"], 120)

    def helper_saves(self) -> None:
        self.world.helper["save_state"](str(self.folder), self.world.tracker.state)

    def test_a_changed_clock_changes_no_play_time(self) -> None:
        for jump in (5 * HOUR, -5 * HOUR, 400 * 24 * HOUR, -400 * 24 * HOUR):
            with self.subTest(jump=jump), tempfile.TemporaryDirectory() as folder:
                self.world = World(Path(folder))
                pid = self._play(HOUR)
                self.world.wall += jump
                self.world.offset = 60
                self.world.run(HOUR)
                ended = self.world.wall
                self._stop(pid)
                session = self.only()
                self.assertEqual((session["seconds"], session["end"], session["utc_offset"]), (2 * HOUR - 30, ended, 60))
                self.assertEqual(session["end"] - session["start"], session["seconds"], "all of it by the corrected clock")

    def test_summer_and_winter_time_change_nothing(self) -> None:
        for before, after in ((60, 120), (120, 60)):
            with self.subTest(after=after), tempfile.TemporaryDirectory() as folder:
                self.world = World(Path(folder))
                self.world.offset = before
                pid = self._play(HOUR)
                self.world.offset = after
                self.world.run(HOUR)
                self._stop(pid)
                self.assertEqual((self.only()["seconds"], self.only()["utc_offset"]), (2 * HOUR - 30, before))

    def test_no_look_ever_adds_more_than_the_cap(self) -> None:
        helper = self.world.helper
        game = {"steam:1": {"game": {"game": "A", "store": "steam", "store_id": "1"}, "active": True}}
        for awake in (-10, 0, 30, 75, 150, 151, 5000):
            for up in (-10, 0, 30, 75, 299, 5000):
                for wall in (-5000, 0, 30, 90000):
                    last = {"wall": 1e9, "awake": 1000, "up": 2000, "offset": 0}
                    now = {"wall": 1e9 + wall, "awake": 1000 + awake, "up": 2000 + up, "offset": 0}
                    first, _ = helper["step"](None, {}, last, game)
                    then, ended = helper["step"](last, first, now, game)
                    added = then["steam:1"]["seconds"]
                    self.assertEqual(ended, [])
                    self.assertTrue(0 <= added <= min(helper["LOOK_CAP"], max(0, up), max(0, awake)), (awake, up, wall, added))

    def test_a_game_restarted_quickly_goes_on_and_one_opened_later_is_new(self) -> None:
        pid = self._play(HOUR)
        self.world.close(pid)
        self.world.run(60)
        pid = self.world.open(CELESTE)
        self.world.run(HOUR)
        self.world.close(pid)
        self.world.run(150)
        self.assertEqual(self.only()["end"] - self.only()["start"], 2 * HOUR + 30)
        self.assertLessEqual(self.only()["seconds"], 2 * HOUR)
        pid = self.world.open(CELESTE)
        self.world.run(HOUR)
        self._stop(pid)
        self.assertEqual(len({s["id"] for s in self.world.sessions()}), 2)

    def test_two_games_at_once_are_two_sessions(self) -> None:
        self.world.start()
        celeste = self.world.open(CELESTE)
        self.world.run(HOUR)
        hades = self.world.open(HADES, r"x64\Hades.exe")
        self.world.run(HOUR)
        self.world.close(celeste)
        self.world.run(HOUR)
        self._stop(hades)
        self.assertEqual(
            {s["game"]: s["seconds"] for s in self.world.sessions()}, {"Celeste": 2 * HOUR - 30, "Hades": 2 * HOUR - 60},
            "the second one is noticed at the next look, and those are rarer while a game runs",
        )

    def test_a_launcher_left_open_is_not_play(self) -> None:
        self.world.start()
        self.world.open(CELESTE, "CelesteLauncher.exe")
        self.world.open(CELESTE, "UnityCrashHandler64.exe")
        self.world.run(NIGHT)
        self.assertEqual((self.world.sessions(), self.world.tracker.state["open"]), ([], {}))

    def test_a_game_opened_for_a_moment_is_no_session(self) -> None:
        self._stop(self._play(60))
        self.assertEqual(self.world.sessions(), [])

    def test_it_writes_about_once_a_minute_while_playing_and_rarely_otherwise(self) -> None:
        writes = []
        real = self.world.helper["replace_file"]
        self.world.helper["replace_file"] = lambda path, data: (writes.append(self.world.up), real(path, data))
        pid = self._play(HOUR)
        self.assertLessEqual(len(writes), 62)
        self.world.close(pid)
        self.world.run(300)
        writes.clear()
        self.world.run(HOUR)
        self.assertLessEqual(len(writes), 13)

    def test_it_gives_way_to_a_game(self) -> None:
        """Looking at every program again and again was felt in games on a handheld with little power."""
        world = self.world
        for number in range(400):
            world.open({"folder": f"C:\\Windows\\Part{number}"})
        matched = []
        real = world.helper["game_of"]
        world.helper["game_of"] = lambda path, games: matched.append(path) or real(path, games)
        world.start()
        self.assertEqual((len(matched), world.tracker.pause()), (400, 30))
        world.open(CELESTE)
        world.run(30)
        self.assertEqual((len(matched), world.tracker.pause()), (401, 60))
        world.run(HOUR)
        self.assertEqual(len(matched), 401, "a program is matched to a game once")
        world.games([CELESTE])
        world.run(60)
        self.assertEqual(len(matched), 802, "a new list of games means looking again")

    def test_the_times_with_a_helper_are_known(self) -> None:
        world = self.world
        began = world.wall
        world.start()
        world.run(HOUR)
        world.sleep(NIGHT)
        world.run(HOUR)
        world.restart_windows()  # the sign-in screen is no gap
        world.start()
        world.run(HOUR)
        self.assertEqual(world.tracker.state["periods"], [[began, world.wall]])
        world.pass_time(2 * HOUR)  # awake, but the helper was not running
        ended = world.wall - 2 * HOUR
        world.start()
        world.run(60)
        self.assertEqual(world.tracker.state["periods"], [[began, ended], [world.wall - 60, world.wall]])
        world.wall += 1000 * 24 * HOUR
        world.run(60)
        self.assertEqual(len(world.tracker.state["periods"]), 3, "a corrected clock must not cover the years in between")


class Shaky:
    """Files that lose their power at one chosen step: before, in the middle of, or after a write."""

    def __init__(self, at: int = -1) -> None:
        self.at, self.steps = at, 0

    def step(self) -> bool:
        self.steps += 1
        return self.steps - 1 == self.at

    def install(self, helper: dict[str, Any]) -> None:
        shaky = self

        class File:
            def __init__(self, fh: Any) -> None:
                self.fh = fh

            def __enter__(self) -> Any:
                return self

            def __exit__(self, *_: object) -> None:
                self.fh.close()

            def __getattr__(self, name: str) -> Any:
                return getattr(self.fh, name)

            def __iter__(self) -> Any:
                return iter(self.fh)

            def write(self, data: bytes) -> None:
                for part in (0, 1, len(data) // 2, len(data) - 1):
                    if shaky.step():
                        self.fh.write(data[:part])
                        self.fh.flush()
                        raise PowerCut
                self.fh.write(data)

        class Os(types.ModuleType):
            def __getattr__(self, name: str) -> Any:
                return getattr(os, name)

            @staticmethod
            def fsync(number: int) -> None:
                if shaky.step():
                    raise PowerCut
                os.fsync(number)

            @staticmethod
            def replace(source: str, target: str) -> None:
                if shaky.step():
                    raise PowerCut
                os.replace(source, target)
                if shaky.step():
                    raise PowerCut

        helper["os"] = Os("os")
        helper["open"] = lambda *a, **k: File(builtins.open(*a, **k))  # noqa: SIM115 - closed by File


class PowerCutTests(WorldTestCase):
    def _evening(self, folder: Path, cut_at: int) -> tuple[World, int]:
        """Two games, one after the other. After a power cut in between, the helper starts again five seconds later."""
        world = World(folder)
        shaky = Shaky(cut_at)
        shaky.install(world.helper)

        def survive(action: Any) -> None:
            try:
                action()
            except PowerCut:
                world.helper = load_helper()
                world.pass_time(5)
                world.start()

        survive(world.start)
        for game in (CELESTE, HADES):
            pid = world.open(game)
            for _ in range(8):
                survive(lambda: world.run(30))
            world.close(pid)
            for _ in range(5):
                survive(lambda: world.run(30))
        return world, shaky.steps

    def test_a_crash_at_every_step_loses_little_and_counts_nothing_twice(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            whole, steps = self._evening(Path(folder), -1)
            expected = [s["seconds"] for s in whole.sessions()]
        self.assertEqual(expected, [210, 210])
        self.assertGreater(steps, 60)
        for cut_at in range(steps):
            with self.subTest(cut_at=cut_at), tempfile.TemporaryDirectory() as folder:
                world, _ = self._evening(Path(folder), cut_at)
                sessions = world.sessions()
                self.assertEqual([s["game"] for s in sessions], ["Celeste", "Hades"])
                self.assertEqual(len({s["id"] for s in sessions}), 2)
                for session in sessions:
                    self.assertTrue(210 - 95 <= session["seconds"] <= 210 + 5, session["seconds"])
                self.assertEqual(world.lines()[-1], b"")

    def test_damaged_lines_are_skipped_and_kept(self) -> None:
        damaged = b'{"format": 1, "log": "abc"}\n{"id": "x", "game"\n\x00\x00\x00\n[1]\n"text"\n{"id": "cut off'
        (self.folder / "sessions.jsonl").write_bytes(damaged)
        self.world.start()
        pid = self.world.open(CELESTE)
        self.world.run(HOUR)
        self.world.close(pid)
        self.world.run(150)
        content = (self.folder / "sessions.jsonl").read_bytes()
        self.assertTrue(content.startswith(damaged + b"\n"))
        self.assertEqual(json.loads(content[len(damaged) + 1:])["game"], "Celeste")

    def test_a_damaged_state_is_put_aside(self) -> None:
        for content in (b"\x00" * 200, b'{"format": 1}', b"[]"):
            (self.folder / "state.json").write_bytes(content)
            self.world.start()
            kept = [p for p in self.folder.glob("state.damaged-*.json") if p.read_bytes() == content]
            self.assertEqual(len(kept), 1)
            self.assertEqual(self.world.state()["open"], {})

    def test_files_of_a_newer_version_are_left_alone(self) -> None:
        for name in ("sessions.jsonl", "state.json"):
            path = self.folder / name
            path.write_bytes(b'{"format": 2, "new": "things"}\n')
            (self.folder / "helper.py").touch()
            before = {p.name: p.read_bytes() for p in self.folder.iterdir() if p.name != "helper.lock"}
            work = self.world.helper["main"]
            self.assertEqual(work(str(self.folder), lambda: (self.world.clocks, self.world.processes), self.fail), 0)
            after = {p.name: p.read_bytes() for p in self.folder.iterdir() if p.name != "helper.lock"}
            self.assertEqual(after, before)
            path.unlink()

    def test_a_full_drive_loses_nothing_that_was_played(self) -> None:
        self.world.start()
        pid = self.world.open(CELESTE)
        self.world.run(HOUR)
        self.world.close(pid)
        self.world.run(90)

        def full(path: str, mode: str) -> Any:
            if mode != "rb":
                raise OSError(28, "No space left on device")
            return builtins.open(path, mode)

        self.world.helper["open"] = full
        for _ in range(5):
            self.world.pass_time(30)
            with self.assertRaises(OSError):
                self.world.tracker.look()
        self.world.helper["open"] = builtins.open
        self.world.run(30)
        self.assertEqual(self.only()["seconds"], HOUR - 30)


class MainTests(WorldTestCase):
    def setUp(self) -> None:
        super().setUp()
        (self.folder / "helper.py").touch()
        # Waiting for the lock takes no real time.
        clock = iter(range(10**9))
        self.fake_time = types.SimpleNamespace(monotonic=lambda: next(clock) / 5, sleep=lambda _: None, time=time.time)
        self.world.helper["time"] = self.fake_time

    def test_only_one_helper_works_at_a_time(self) -> None:
        world, seconds_helper = self.world, load_helper()
        seconds_helper["time"] = self.fake_time
        world.open(CELESTE)
        looks = []

        def never() -> Any:
            raise AssertionError("the second helper must not begin")

        def wait(seconds: int) -> None:
            world.pass_time(seconds)
            looks.append(seconds)
            if len(looks) == 10:
                before = world.state()
                self.assertEqual(seconds_helper["main"](str(self.folder), never), 0)
                self.assertEqual(world.state(), before)
            if len(looks) == 20:
                (self.folder / "helper.py").unlink()
            self.assertLess(len(looks), 21, "it must end when it is turned off")

        self.assertEqual(world.helper["main"](str(self.folder), lambda: (world.clocks, world.processes), wait), 0)
        self.assertEqual(self.only()["seconds"], sum(looks[:-1]), "turned off in the middle of a game, it is written down at once")
        self.assertIsNotNone(world.helper["hold_lock"](str(self.folder)))

    def test_a_busy_file_does_not_end_the_helper(self) -> None:
        world, looks = self.world, []
        world.open(CELESTE)

        def wait(seconds: int) -> None:
            world.pass_time(seconds)
            looks.append(seconds)
            if len(looks) == 20:
                (self.folder / "helper.py").unlink()
            self.assertLess(len(looks), 21, "it must end when it is turned off")

        def processes() -> Any:
            if len(looks) == 5:
                raise OSError("busy")
            return world.processes()

        world.helper["main"](str(self.folder), lambda: (world.clocks, processes), wait)
        self.assertEqual(self.only()["seconds"], sum(looks[:-1]))
        self.assertEqual(set(looks), {60}, "a game runs, so it looks less often")


# Runs the installed helper as a program of its own, with time going 200 times as fast and one made-up game.
_AS_A_TASK = r"""
import sys, time
path, game = sys.argv[1:]
helper = {"__name__": "ally_playtime"}
exec(compile(open(path, encoding="utf-8").read(), path, "exec"), helper)
begin, wall = time.monotonic(), time.time() - 86400
def clocks():
    gone = (time.monotonic() - begin) * 200
    return {"wall": wall + gone, "awake": 1000 + gone, "up": 1000 + gone, "offset": 60}
def processes():
    return [(7, game + "\\Game.exe", 1, time.monotonic() - begin)]
helper["LEAST_CPU"] = 0
import os
helper["main"](os.path.dirname(path), lambda: (clocks, processes), lambda seconds: time.sleep(seconds / 200))
"""


class Handheld:
    """Runs the handheld's Python for real in a folder of its own. Scheduled tasks are only pretended."""

    mode_name = "remote_ssh"

    def __init__(self, root: Path) -> None:
        self.root, self.home = root, root / "home"
        self.home.mkdir()
        self.data = self.home / "playtime"
        self.task: list[str] = []
        self.helper: subprocess.Popen[bytes] | None = None
        self.powershell: list[str] = []
        self.signed_in = self.can_stop = self.can_remove = True
        self.python = sys.executable
        self.lost_after_register = False
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("ALLY_COMPANION_")}
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), ALLY_COMPANION_CONFIG_DIR=str(self.home))

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        if self.lost_after_register and self.task:
            return CommandResult(255, "", "Connection reset")
        done = subprocess.run(
            [sys.executable, "-B", "-"], input=script, env=self.env, capture_output=True, text=True, encoding="utf-8",
            timeout=90, check=False,
        )
        return CommandResult(done.returncode, done.stdout, done.stderr)

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        self.powershell.append(script)
        if script == tracker._PS_RESOLVE_PYTHON:
            return CommandResult(0, self.python, "")
        if "Register-ScheduledTask -TaskName $name -Action" in script:
            self.stop()
            path = script.split('-B "')[1].split('"')[0].replace("''", "'")
            self.task = [path]
            if self.signed_in:
                self.helper = subprocess.Popen([sys.executable, "-B", "-c", _AS_A_TASK, path, CELESTE["folder"]], env=self.env)
            return CommandResult(0, '{"ok":true}', "")
        if self.can_stop:
            self.stop()
        if self.can_remove:
            self.task = []
        return CommandResult(0, json.dumps({"ok": True, "left": bool(self.task)}), "")

    def stop(self) -> None:
        if self.helper:
            self.helper.kill()
            self.helper.wait()
            self.helper = None


class SwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.handheld = Handheld(Path(tmp.name))
        self.addCleanup(self.handheld.stop)
        self.installed = [
            {"name": g["name"], "install_dir": g["folder"], "store": g["store"], "id": g["store_id"]} for g in (CELESTE, HADES)
        ]

    def _sessions(self) -> list[dict[str, Any]]:
        path = self.handheld.data / "sessions.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [entry for entry in map(json.loads, lines) if "id" in entry]

    def test_off_is_the_default_and_looking_changes_nothing(self) -> None:
        status = tracker.tracker_status(self.handheld)
        self.assertEqual((status["on"], status["running"], status["problem"]), (False, False, ""))
        self.assertFalse(tracker.update_game_list(self.handheld, self.installed)["on"])
        self.assertEqual((list(self.handheld.home.iterdir()), self.handheld.powershell), ([], []))

    def test_on_and_off_again(self) -> None:
        status = tracker.turn_on(self.handheld, self.installed)
        self.assertEqual((status["on"], status["running"], status["outdated"], status["problem"]), (True, True, False, ""))
        time.sleep(1.5)  # five minutes for the helper
        self.assertEqual(tracker.tracker_status(self.handheld)["playing"], ["Celeste"])
        self.assertEqual(tracker.turn_off(self.handheld), {"ok": True, "on": False, "data_deleted": False})
        self.assertEqual((self.handheld.task, (self.handheld.data / "helper.py").exists()), ([], False))
        sessions = self._sessions()
        self.assertEqual([s["game"] for s in sessions], ["Celeste"])
        self.assertGreaterEqual(sessions[0]["seconds"], 60)
        self.assertFalse(tracker.tracker_status(self.handheld)["on"])

        tracker.turn_on(self.handheld, self.installed)
        self.assertEqual(self._sessions(), sessions, "what was collected before is still there, once")
        for _ in range(2):  # the second time only the copy of the app on the handheld itself is left
            copies = self.handheld.home / "synced" / "abc"
            copies.mkdir(parents=True, exist_ok=True)
            for name in ("playtime.json", "playtime.damaged-1.json", "playnite.json", "saves.json"):
                (copies / name).write_text("{}")
            tracker.turn_off(self.handheld)
            self.assertTrue((copies / "playtime.json").exists())
            tracker.turn_off(self.handheld, delete_data=True)
            self.assertFalse(self.handheld.data.exists())
            self.assertEqual(sorted(p.name for p in copies.iterdir()), ["playnite.json", "saves.json"])

    def test_the_task_needs_no_administrator_and_goes_on_without_a_charger(self) -> None:
        tracker.turn_on(self.handheld, self.installed)
        script = next(s for s in self.handheld.powershell if "-AtLogOn" in s)
        for part in (
            "'AllyCompanion-Playtime'", "-AtLogOn -User $me.Name", "-LogonType Interactive -RunLevel Limited", "-AllowStartIfOnBatteries",
            "-DontStopIfGoingOnBatteries", "-ExecutionTimeLimit ([TimeSpan]::Zero)", "-MultipleInstances IgnoreNew",
        ):
            self.assertIn(part, script)
        self.assertNotRegex(script, r"\{(task|helper|pythonw)\}|-RunLevel Highest")

    def test_turning_on_twice_keeps_one_helper(self) -> None:
        tracker.turn_on(self.handheld, self.installed)
        first = self.handheld.helper
        tracker.turn_on(self.handheld, self.installed)
        self.assertIsNotNone(first.returncode if first else None)
        self.assertTrue(tracker.tracker_status(self.handheld)["running"])

    def test_a_helper_that_does_not_start_is_not_reported_as_on(self) -> None:
        self.handheld.signed_in = False
        with unittest.mock.patch.object(tracker, "START_SECONDS", 1), self.assertRaisesRegex(SafetyViolationError, "Sign in to Windows"):
            tracker.turn_on(self.handheld, self.installed)
        self.assertEqual((self.handheld.task, (self.handheld.data / "helper.py").exists()), ([], False))

    def test_a_new_helper_that_cannot_start_yet_does_not_turn_it_off(self) -> None:
        tracker.turn_on(self.handheld, self.installed)
        path = self.handheld.data / "helper.py"
        path.write_text(path.read_text(encoding="utf-8").replace("\nVERSION = 2\n", "\nVERSION = 1\n"), encoding="utf-8")
        self.assertTrue(tracker.update_game_list(self.handheld, self.installed)["outdated"])
        self.handheld.signed_in = False
        with unittest.mock.patch.object(tracker, "START_SECONDS", 1), self.assertRaises(SafetyViolationError):
            tracker.turn_on(self.handheld, self.installed, updating=True)
        self.assertTrue(self.handheld.task, "it begins at the next sign-in")
        self.assertIn("\nVERSION = 2\n", path.read_text(encoding="utf-8"))
        self.assertFalse(tracker.update_game_list(self.handheld, self.installed)["outdated"])

    def test_a_heartbeat_from_before_is_not_enough(self) -> None:
        tracker.turn_on(self.handheld, self.installed)
        self.handheld.stop()
        self.assertIn("not being counted", tracker.tracker_status(self.handheld)["problem"])
        self.handheld.signed_in = False
        with unittest.mock.patch.object(tracker, "START_SECONDS", 1), self.assertRaisesRegex(SafetyViolationError, "did not start"):
            tracker.turn_on(self.handheld, self.installed)

    def test_a_connection_lost_while_turning_on_is_no_success(self) -> None:
        self.handheld.lost_after_register = True
        with self.assertRaisesRegex(SafetyViolationError, "stopped answering.*Check whether play time tracking is on"):
            tracker.turn_on(self.handheld, self.installed)

    def test_without_python_nothing_is_changed(self) -> None:
        self.handheld.python = ""
        with self.assertRaisesRegex(SafetyViolationError, "is missing a part"):
            tracker.turn_on(self.handheld, self.installed)
        self.assertFalse(self.handheld.data.exists())

    def test_a_helper_that_windows_does_not_stop_ends_by_itself(self) -> None:
        tracker.turn_on(self.handheld, self.installed)
        self.handheld.can_stop = False
        tracker.turn_off(self.handheld)
        helper = self.handheld.helper
        self.assertEqual(helper.wait(timeout=10) if helper else None, 0)

    def test_a_task_that_stays_is_said_openly(self) -> None:
        tracker.turn_on(self.handheld, self.installed)
        self.handheld.can_remove = False
        with self.assertRaisesRegex(SafetyViolationError, "Windows kept the sign-in task"):
            tracker.turn_off(self.handheld)
        self.assertFalse(tracker.tracker_status(self.handheld)["on"])

    def test_data_and_helpers_of_newer_versions_stay(self) -> None:
        self.handheld.data.mkdir()
        newer = '{"format": 2, "log": "abc"}\n'
        (self.handheld.data / "sessions.jsonl").write_text(newer, encoding="utf-8")
        for action in (
            lambda: tracker.turn_on(self.handheld, self.installed),
            lambda: tracker.turn_off(self.handheld, delete_data=True),
        ):
            with self.assertRaisesRegex(SafetyViolationError, "newer version of Ally Companion"):
                action()
        tracker.turn_off(self.handheld)
        self.assertEqual((self.handheld.data / "sessions.jsonl").read_text(encoding="utf-8"), newer)
        (self.handheld.data / "sessions.jsonl").unlink()
        helper = tracker.HELPER_SOURCE.replace("VERSION = 1\n", "VERSION = 7\n")
        (self.handheld.data / "helper.py").write_text(helper, encoding="utf-8")
        tracker.turn_on(self.handheld, self.installed)
        self.assertEqual((self.handheld.data / "helper.py").read_text(encoding="utf-8"), helper)

    def test_nothing_happens_while_the_handheld_is_busy(self) -> None:
        with tracker.device_operation(self.handheld, "saves.backup"), self.assertRaises(OperationLockedError):
            tracker.turn_on(self.handheld, self.installed)
        self.assertFalse(self.handheld.data.exists())

    def test_the_list_for_the_helper(self) -> None:
        games = tracker.game_list([
            *self.installed,
            {"name": "Moved", "install_dir": "E:\\SteamArchive\\steamapps\\common\\Moved", "store": "steam_archived", "id": "5"},
            {"name": "", "install_dir": "C:\\X", "store": "gog", "id": "6"},
            {"name": "No Folder", "store": "gog", "id": "7"},
        ])
        self.assertEqual([(g["name"], g["store"], g["store_id"]) for g in games],
                         [("Celeste", "steam", "504230"), ("Hades", "epic", "Min"), ("Moved", "steam", "5")])
        tracker.turn_on(self.handheld, self.installed)
        self.assertEqual(tracker.update_game_list(self.handheld, self.installed[:1]), {"ok": True, "on": True, "outdated": False, "games": 1})
        saved = json.loads((self.handheld.data / "games.json").read_text(encoding="utf-8"))
        self.assertEqual([g["name"] for g in saved["games"]], ["Celeste"])

    def test_the_versions_in_the_helper_and_the_app_are_the_same(self) -> None:
        self.assertEqual(load_helper()["VERSION"], tracker.HELPER_VERSION)
        self.assertTrue(tracker.HELPER_SOURCE.isascii())


@unittest.skipUnless(os.name == "nt", "asks Windows itself")
class WindowsPartsTests(unittest.TestCase):
    def test_windows_answers(self) -> None:
        clocks, processes = load_helper()["windows_parts"]()
        first, second = clocks(), clocks()
        self.assertGreaterEqual(second["awake"], first["awake"])
        self.assertAlmostEqual(first["wall"], time.time(), delta=5)
        self.assertLessEqual(first["awake"], first["up"] + 1)
        self.assertEqual(first["offset"], time.localtime().tm_gmtoff // 60)
        mine = [p for p in processes() if p[0] == os.getpid()]
        self.assertEqual(os.path.normcase(mine[0][1]), os.path.normcase(os.path.realpath(sys._base_executable)))
        self.assertEqual(processes.__name__, "at_once")

    def _parts(self, source: str = "") -> tuple[Any, Any]:
        """The helper's way to ask, and Windows' own functions as it uses them."""
        helper: dict[str, Any] = {"__name__": "ally_playtime"}
        exec(compile(source or tracker.HELPER_SOURCE, "helper.py", "exec"), helper)  # noqa: S102 - our own helper
        import ctypes

        dlls = {}

        class Watched(types.ModuleType):
            def __getattr__(self, name: str) -> Any:
                return getattr(ctypes, name)

            def WinDLL(self, name: str, **options: Any) -> Any:
                return dlls.setdefault(name, ctypes.WinDLL(name, **options))

        helper["ctypes"] = Watched("ctypes")
        return helper["windows_parts"]()[1], dlls["kernel32"]

    def test_no_program_is_opened(self) -> None:
        processes, kernel = self._parts()
        opened = []
        real = kernel.OpenProcess
        kernel.OpenProcess = lambda *args: opened.append(args[2]) or real(*args)
        first = processes()
        self.assertGreater(len(first), 10)
        self.assertLessEqual(len(opened), len([p for p in first if p[1][1:2] != ":"]), "only for a drive without a letter")
        opened.clear()
        processes()
        self.assertEqual(opened, [])

    def test_the_quick_way_says_the_same_as_the_slow_one(self) -> None:
        quick, _ = self._parts()
        slow, _ = self._parts(tracker.HELPER_SOURCE.replace('if struct.calcsize("P") != 8:', "if True:"))
        self.assertEqual((quick.__name__, slow.__name__), ("at_once", "one_by_one"))
        before, one, after = ({p[0]: p for p in ask()} for ask in (quick, slow, quick))
        both = [p for p in one if p in before and p in after and before[p][2] == one[p][2]]
        self.assertGreater(len(both), 10)
        for pid in both:
            self.assertEqual(before[pid][1].lower(), one[pid][1].lower())
            self.assertTrue(before[pid][3] <= one[pid][3] <= after[pid][3], (before[pid], one[pid], after[pid]))
        self.assertLessEqual(len(one.keys() & after.keys() - before.keys()), 5)

    def test_a_long_answer_gets_more_room(self) -> None:
        small, _ = self._parts(tracker.HELPER_SOURCE.replace("1 << 20", "1 << 10"))
        self.assertEqual(small.__name__, "at_once")
        self.assertIn(os.getpid(), [p[0] for p in small()])


if __name__ == "__main__":
    unittest.main()
