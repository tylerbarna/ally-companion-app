"""The Playtime page: switching it on and off from any computer, the numbers it gets, and what it says without an answer."""

from __future__ import annotations

import itertools
import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from threading import Thread
from typing import Any
from unittest import mock

from ally_companion.config import CompanionConfig, save_config
from ally_companion.features import playtime_stats, playtime_tracker
from ally_companion.themes import THEMES, build, contrast
from ally_companion.transport.base import CommandResult
from ally_companion.web import playtime, server
from ally_companion.web.server import ConsoleState, create_server
from ally_companion.web.ui import render_console_html
from tests.test_playtime_tracker import CELESTE, HADES
from tests.test_playtime_tracker import Handheld as _Tracked

INSTALLED = [{"name": g["name"], "install_dir": g["folder"], "store": g["store"], "id": g["store_id"]} for g in (CELESTE, HADES)]
HEADER = '{"format": 1, "log": "first"}'


class Handheld(_Tracked):
    """The handheld of the tracker's own tests, which can also be asleep and counts the questions."""

    asleep = False

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.asked = 0

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.asked += 1
        if self.asleep:
            return CommandResult(255, "", "ssh: connect to host handheld port 22: Operation timed out")
        return super().run_python(script, timeout)

    def played(self, *sessions: dict[str, Any]) -> None:
        self.data.mkdir(exist_ok=True)
        path = self.data / "sessions.jsonl"
        lines = [] if path.exists() else [HEADER]
        with open(path, "a", encoding="utf-8", newline="") as fh:
            fh.write("".join(line + "\n" for line in [*lines, *map(json.dumps, sessions)]))


def session(number: int, *, days_ago: float = 0.5, seconds: int = 3600, **more: Any) -> dict[str, Any]:
    start = int(time.time() - days_ago * 86400)
    return {
        "id": f"s{number}", "game": "Celeste", "store": "steam", "store_id": "504230", "start": start, "end": start + seconds,
        "seconds": seconds, "source": "tracker", "utc_offset": 0, **more,
    }


class _AppCase(unittest.TestCase):
    demo = False

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.handheld = Handheld(self.root)
        self.addCleanup(self.handheld.stop)
        games = mock.patch.object(playtime, "list_installed_games", lambda *_a, **_k: {"games": self.installed})
        games.start()
        self.addCleanup(games.stop)
        self.installed: list[dict[str, Any]] = INSTALLED
        self.state = self.computer("one")

    def computer(self, name: str) -> ConsoleState:
        """Open the app on one more computer that manages the same handheld."""
        self.on(name)
        cfg = CompanionConfig(host="handheld.test", ssh_user="Player")
        save_config(cfg)
        web, state = create_server(port=0, cfg=cfg, transport_override=None if self.demo else self.handheld, demo=self.demo)
        Thread(target=web.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(state.cleanup)
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        return state

    def on(self, name: str) -> None:
        env = mock.patch.dict("os.environ", {
            "ALLY_COMPANION_CONFIG_DIR": str(self.root / name), "ALLY_COMPANION_DEVICE_LOCK_DIR": str(self.root / "lock"),
        })
        env.start()
        self.addCleanup(env.stop)

    def ask(self, path: str, body: dict[str, Any] | None = None, *, state: ConsoleState | None = None, token: str = "") -> tuple[int, Any]:
        state = state or self.state
        req = urllib.request.Request(
            f"http://127.0.0.1:{state.port}{path}", data=None if body is None else json.dumps(body).encode(),
            headers={"X-Ally-Token": token or state.token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def page(self, query: str = "fresh=1&now=1", state: ConsoleState | None = None) -> dict[str, Any]:
        code, out = self.ask(f"/api/playtime?{query}", state=state)
        self.assertEqual(code, 200, out)
        return dict(out)

    def switch(self, on: bool, state: ConsoleState | None = None, **body: Any) -> str:
        """Turn it on or off and return the error, if any."""
        state = state or self.state
        code, out = self.ask(f"/api/playtime/{'on' if on else 'off'}", body, state=state)
        self.assertEqual(code, 200, out)
        end = time.monotonic() + 60
        while state.playtime.working():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)
        job = state.job_manager.get(out["job"]["job_id"])
        assert job is not None
        return job.error or ""


class SwitchTests(_AppCase):
    def test_it_is_off_until_someone_turns_it_on(self) -> None:
        out = self.page()
        self.assertEqual((out["known"], out["reachable"], out["on"], out["running"], out["stats"]), (True, True, False, False, None))
        self.assertEqual((list(self.handheld.home.iterdir()), self.handheld.powershell), ([], []))
        self.assertEqual(self.switch(True), "")
        out = self.page()
        self.assertEqual((out["on"], out["running"], out["problem"]), (True, True, ""))
        self.assertEqual([g["name"] for g in json.loads((self.handheld.data / "games.json").read_text())["games"]], ["Celeste", "Hades"])

    def test_every_computer_sees_and_changes_the_same_switch(self) -> None:
        self.switch(True)
        other = self.computer("two")
        self.assertTrue(self.page(state=other)["running"])
        self.assertEqual(self.switch(False, state=other), "")
        self.on("one")
        self.assertFalse(self.page()["on"])
        self.assertFalse((self.handheld.data / "helper.py").exists())

    def test_turning_off_keeps_the_play_time_unless_asked(self) -> None:
        self.handheld.played(session(1))
        self.switch(True)
        self.page()
        self.switch(False)
        self.assertGreaterEqual(self.page()["stats"]["total_seconds"], 3600)
        for body in ({"delete_data": "yes"}, {"delete_data": 1}):
            self.switch(False, **body)
            self.assertTrue((self.handheld.data / "sessions.jsonl").exists())
        self.switch(False, delete_data=True)
        self.assertFalse(self.handheld.data.exists())
        self.assertIsNone(self.page()["stats"])
        self.assertEqual(self.ask("/api/playtime/on", {"delete_data": True})[0], 400)

    def test_an_error_is_told_and_nothing_is_claimed(self) -> None:
        self.installed = []
        self.assertIn("could not read which games are installed", self.switch(True))
        self.assertFalse(self.handheld.data.exists())
        self.installed = INSTALLED
        self.handheld.python = ""
        self.assertIn("is missing a part", self.switch(True))
        self.assertFalse(self.page()["on"])

    def test_only_with_the_key_of_this_window(self) -> None:
        for path, body in (("/api/playtime", None), ("/api/playtime/on", {}), ("/api/playtime/off", {"delete_data": True})):
            self.assertIn(self.ask(path, body, token="wrong")[0], (401, 403))
        self.assertEqual((self.handheld.asked, self.handheld.powershell), (0, []))


class AwayTests(_AppCase):
    def test_asleep_it_shows_the_copy_and_never_says_that_it_is_on(self) -> None:
        self.handheld.played(session(1))
        self.switch(True)
        self.page()
        self.handheld.asleep = True
        out = self.page()
        self.assertEqual((out["reachable"], out["running"], out["playing"]), (False, False, []))
        self.assertTrue(out["problem"])
        self.assertGreaterEqual(out["stats"]["total_seconds"], 3600)  # the pretended handheld plays on, much faster
        self.assertLess(time.time() - out["fetched_at"], 60)

    def test_a_window_opened_while_it_sleeps_knows_nothing_about_the_switch(self) -> None:
        self.handheld.asleep = True
        out = self.page("")
        self.assertEqual((out["asked"], out["known"], self.handheld.asked), (False, False, 0))
        out = self.page()
        self.assertEqual((out["asked"], out["known"], out["reachable"], out["on"]), (True, False, False, False))

    def test_without_a_handheld_nothing_is_asked(self) -> None:
        with self.state.edit_config() as cfg:
            cfg.host = ""
        self.assertFalse(self.page()["asked"])
        self.assertEqual(self.handheld.asked, 0)

    def test_another_handheld_starts_from_nothing(self) -> None:
        self.handheld.played(session(1))
        self.switch(True)
        self.assertTrue(self.page()["on"])
        with self.state.edit_config() as cfg:
            cfg.host = "second.test"
        out = self.page("")
        self.assertEqual((out["known"], out["on"], out["stats"]), (False, False, None))

    def test_an_answer_for_the_handheld_before_is_not_used(self) -> None:
        cfg, _ = self.state.playtime._handheld()
        with self.state.edit_config() as now:
            now.host = "second.test"
        self.state.playtime._handheld()
        self.state.playtime._learn(cfg, {"on": True, "running": True})
        self.assertIsNone(self.state.playtime.tracker)


class AskingTests(_AppCase):
    def test_the_handheld_is_asked_about_once_a_minute_and_only_by_an_open_page(self) -> None:
        self.switch(True)
        self.page()
        before = self.handheld.asked
        for query in ("", "preset=today", "fresh=1", "preset=year&fresh=1"):
            self.page(query)
        self.assertEqual(self.handheld.asked, before)
        self.state.playtime.asked_at = time.monotonic() - playtime.ASK_SECONDS - 1
        self.page("preset=all")
        self.assertEqual(self.handheld.asked, before)
        self.page("fresh=1")
        self.assertEqual(self.handheld.asked, before + 2)

    def test_while_it_is_off_it_is_asked_rarely(self) -> None:
        self.page()
        before = self.handheld.asked
        self.state.playtime.asked_at = time.monotonic() - playtime.ASK_SECONDS - 1
        self.page("fresh=1")
        self.assertEqual(self.handheld.asked, before)
        self.state.playtime.asked_at = time.monotonic() - playtime.ASK_WHILE_OFF_SECONDS - 1
        self.page("fresh=1")
        self.assertGreater(self.handheld.asked, before)

    def test_what_was_played_meanwhile_is_added(self) -> None:
        self.switch(True)
        self.handheld.played(session(1))
        first = self.page()["stats"]["total_seconds"]
        self.handheld.played(session(2, days_ago=0.2, seconds=600))
        self.assertGreaterEqual(self.page()["stats"]["total_seconds"], first + 600)

    def test_a_copy_that_cannot_be_saved_is_told(self) -> None:
        self.switch(True)
        real = playtime.read_playtime

        def full(transport: Any, **known: Any) -> Any:
            if transport is not None:
                raise OSError("The disk is full.")
            return real(transport, **known)

        with mock.patch.object(playtime, "read_playtime", full):
            self.assertIn("The disk is full.", self.page()["problem"])

    def test_a_file_that_is_being_replaced_is_read_a_moment_later(self) -> None:
        self.switch(True)
        shaky = (
            "import builtins, io\n_open, _left = open, [2]\ndef _shaky(path, *a, **k):\n"
            "    if str(path).endswith('state.json') and _left[0]:\n        _left[0] -= 1\n        raise PermissionError(13, 'in use')\n"
            "    return _open(path, *a, **k)\nbuiltins.open = _shaky\n"
        )
        real = self.handheld.run_python
        with mock.patch.object(self.handheld, "run_python", lambda script, timeout=30: real(shaky + script, timeout)):
            out = self.page()
        self.assertEqual((out["on"], out["running"], out["problem"], bool(out["stats"] is None or out["stats"]["coverage"])), (True, True, "", True))


class RangeTests(_AppCase):
    def setUp(self) -> None:
        super().setUp()
        self.handheld.played(
            session(1, days_ago=2), session(2, days_ago=40, seconds=1800),
            session(3, days_ago=3, seconds=600, game="Hades", store="xbox", store_id="Hades"),
        )
        self.page()

    def test_ranges_and_filters(self) -> None:
        self.assertEqual(self.page("preset=7d")["stats"]["total_seconds"], 4200)
        self.assertEqual(self.page("preset=all")["stats"]["total_seconds"], 6000)
        self.assertEqual(self.page("preset=all&game=steam:504230")["stats"]["total_seconds"], 5400)
        out = self.page("preset=all&store=xbox")
        self.assertEqual((out["stats"]["total_seconds"], out["stores"]), (600, ["steam", "xbox"]))
        self.assertEqual([g["game"] for g in out["games"]], ["Celeste", "Hades"])  # the choices stay complete
        day = playtime_stats._date(int((time.time() - 40 * 86400) // 86400))
        self.assertEqual(self.page(f"preset=custom&start={day}&end={day}")["stats"]["total_seconds"], 1800)

    def test_a_range_that_makes_no_sense_is_explained(self) -> None:
        for query, said in (
            ("preset=custom", "Choose the first and the last day"),
            ("preset=custom&start=2026-13-01&end=2026-12-01", "Choose the first and the last day"),
            ("preset=custom&start=0001-01-01&end=9999-12-31", "between the years 2000 and 2099"),
            ("preset=custom&start=2026-12-02&end=2026-12-01", "first day is after the last"),
            ("preset=nonsense", "Unknown time range"),
            ("utc_offset=x", "Choose the first"),
        ):
            code, out = self.ask(f"/api/playtime?{query}")
            self.assertEqual(code, 400, query)
            self.assertIn(said, out["error"])

    def test_the_most_played_game_of_each_time(self) -> None:
        noon = int(time.time()) // 86400 * 86400 - 5 * 86400 + 12 * 3600
        parts = [
            session(9, start=noon, end=noon + 3600), session(8, start=noon + 7 * 3600, end=noon + 7 * 3600 + 1200, seconds=1200, game="Hades", store="xbox", store_id="H"),
            session(7, start=noon + 7 * 3600, end=noon + 7 * 3600 + 600, seconds=600),
        ]
        out = playtime_stats.playtime_stats(parts, now=time.time())
        self.assertEqual([g and (g["game"], g["seconds"]) for g in out["favorite_by_time"]], [None, None, ("Celeste", 3600), ("Hades", 1200)])
        best = [g for g in out["favorite_by_weekday"] if g]
        self.assertEqual([(g["game"], g["seconds"]) for g in best], [("Celeste", 4200)])


class NewGamesTests(_AppCase):
    def setUp(self) -> None:
        super().setUp()
        self.play = self.state.playtime
        self.play.follows_games = True

    def tell(self, games: list[dict[str, Any]], *, cfg: CompanionConfig | None = None) -> bool:
        thread = self.play.games_changed(cfg or self.state.config_snapshot(), self.handheld, games)
        if thread:
            thread.join(30)
        return thread is not None

    def names(self) -> list[str]:
        return [g["name"] for g in json.loads((self.handheld.data / "games.json").read_text())["games"]]

    def test_a_new_game_is_told_once(self) -> None:
        self.switch(True)
        more = [*INSTALLED, {"name": "Balatro", "install_dir": r"C:\Games\Balatro", "store": "steam", "id": "2379780"}]
        self.assertFalse(self.tell(INSTALLED))
        self.assertTrue(self.tell(more))
        self.assertEqual(self.names(), ["Celeste", "Hades", "Balatro"])
        self.assertFalse(self.tell(more))

    def test_an_old_helper_is_replaced_by_itself(self) -> None:
        self.switch(True)
        path = self.handheld.data / "helper.py"
        newest = path.read_text(encoding="utf-8")
        path.write_text(newest.replace("\nVERSION = 2\n", "\nVERSION = 1\n"), encoding="utf-8")
        self.play._told.clear()
        before = self.handheld.helper
        self.assertTrue(self.tell(INSTALLED))
        self.assertEqual(path.read_text(encoding="utf-8"), newest)
        self.assertIsNot(self.handheld.helper, before)
        self.assertTrue(playtime.tracker_status(self.handheld)["running"])

    def test_a_list_that_could_not_be_read_changes_nothing(self) -> None:
        self.switch(True)
        self.assertFalse(self.tell([]))
        self.assertEqual(self.names(), ["Celeste", "Hades"])

    def test_while_it_is_off_the_handheld_is_left_alone(self) -> None:
        self.assertTrue(self.tell(INSTALLED))  # nobody knew yet that it is off
        before = self.handheld.asked
        self.assertFalse(self.tell(INSTALLED[:1]))
        self.assertEqual((self.handheld.asked, self.handheld.data.exists()), (before, False))

    def test_turned_on_elsewhere_it_is_told_again(self) -> None:
        self.tell(INSTALLED)
        self.switch(True, state=self.computer("two"))
        self.on("one")
        out = self.page()
        self.assertTrue(out["on"], out["problem"])
        self.assertTrue(self.tell(INSTALLED[:1]))
        self.assertEqual(self.names(), ["Celeste"])

    def test_a_refresh_never_waits_for_it_or_fails(self) -> None:
        self.switch(True)
        self.handheld.asleep = True
        with mock.patch("threading.excepthook") as crashed:
            self.assertTrue(self.tell(INSTALLED[:1]))
            self.assertTrue(self.tell(INSTALLED[:1]))  # it was not told, so the next refresh tries again
        crashed.assert_not_called()
        with mock.patch.object(playtime, "update_game_list", side_effect=lambda *_a: time.sleep(1.5) or {"on": True, "outdated": False}):
            start = time.monotonic()
            thread = self.play.games_changed(self.state.config_snapshot(), self.handheld, INSTALLED[:1])
            self.assertLess(time.monotonic() - start, 0.5)
            self.assertIsNone(self.play.games_changed(self.state.config_snapshot(), self.handheld, INSTALLED))
            assert thread is not None
            thread.join(30)

    def test_every_refresh_of_the_overview_passes_the_games_on(self) -> None:
        self.switch(True)
        self.play._told.clear()
        self.handheld.probe = lambda: {"ok": True}  # type: ignore[attr-defined]
        locked = {**INSTALLED[1], "exclude_reason": "Protected"}  # not for mods, but it is played like any other
        mine = {"name": "My Tool", "install_dir": r"C:\Tool", "store": "custom", "id": "1"}
        snap = {"games": [INSTALLED[0], mine], "excluded": [locked], "system": {}}
        told: list[Any] = []
        with (
            mock.patch.object(server, "collect_overview_snapshot", lambda *_a, **_k: dict(snap)),
            mock.patch.object(playtime, "update_game_list", side_effect=lambda _tx, games: told.append(games) or {"on": True, "outdated": False}),
        ):
            self.assertEqual(self.ask("/api/overview?force=1")[0], 200)
            end = time.monotonic() + 10
            while not told and time.monotonic() < end:
                time.sleep(0.02)
        self.assertEqual([[g["name"] for g in games] for games in told], [["Celeste", "Hades"]])


class PreviewTests(_AppCase):
    demo = True

    def test_it_can_be_tried_and_nothing_leaves_the_app(self) -> None:
        with mock.patch.object(playtime, "tracker_status", side_effect=AssertionError), mock.patch.object(playtime, "turn_off", side_effect=AssertionError):
            out = self.page("preset=all")
            self.assertTrue(out["on"] and out["running"])
            self.assertGreater(out["stats"]["sessions"], 60)
            self.assertGreaterEqual(len(out["games"]), 5)
            self.assertEqual(self.switch(False, delete_data=True), "")
            out = self.page()
            self.assertEqual((out["on"], out["stats"]), (False, None))
            self.switch(True)
            self.assertTrue(self.page()["on"])
        self.assertFalse((self.root / "one" / "synced").exists())

    def test_the_sample_is_the_same_every_time_and_possible(self) -> None:
        sessions = playtime.demo_sessions()
        self.assertEqual([s["game"] for s in sessions], [s["game"] for s in playtime.demo_sessions()])
        for before, after in itertools.pairwise(sessions):
            self.assertLessEqual(before["end"], after["start"])
        self.assertTrue(all(0 < s["seconds"] <= s["end"] - s["start"] for s in sessions))
        self.assertLessEqual(sessions[-1]["end"], time.time())


class PageTests(unittest.TestCase):
    html = render_console_html("token")

    def test_the_bars_can_be_seen_in_every_theme(self) -> None:
        for theme in THEMES:
            for base in filter(None, (theme.light, theme.dark)):
                colors = build(base)
                self.assertGreaterEqual(contrast(colors["accent"], colors["surface"]), 3, theme.id)

    def test_names_of_games_never_become_part_of_the_page(self) -> None:
        start = self.html.index("/* --- Playtime.")
        script = self.html[start:self.html.index("const BACKUP_KINDS", start)]
        self.assertEqual(re.findall(r"innerHTML = (.*)", script), ["coverBox({ store: g.store, id: g.store_id, name: g.game });"])

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_scales_and_times(self) -> None:
        script = self.html
        cut = "\n".join(
            script[(at := script.index(head)):script.index("\n}\n", at) + 3] for head in ("function fmtPlay", "function playScale")
        )
        checks = """
const out = { times: [0, 20, 60, 3540, 3600, 5400, 36000, 400000].map(fmtPlay) };
out.scales = [30, 299, 1200, 5000, 14400, 90000, 5e6].map((v) => playScale(v, false));
out.counts = [1, 3, 9, 41, 900].map((v) => playScale(v, true));
console.log(JSON.stringify(out));
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "check.js"
            path.write_text(cut + checks, encoding="utf-8")
            done = subprocess.run(["node", str(path)], capture_output=True, text=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        out = json.loads(done.stdout)
        self.assertEqual(out["times"][:7], ["0 min", "under 1 min", "1 min", "59 min", "1 h", "1 h 30 min", "10 h"])
        for most, scale in zip((30, 299, 1200, 5000, 14400, 90000, 5e6), out["scales"], strict=True):
            self.assertGreaterEqual(scale["top"], most)
            self.assertLessEqual(len(scale["texts"]), 5)
        for most, scale in zip((1, 3, 9, 41, 900), out["counts"], strict=True):
            self.assertGreaterEqual(scale["top"], most)
            self.assertTrue(all(re.fullmatch(r"[\d,.\s]+", text) for text in scale["texts"]), scale)

    def test_the_tracker_is_named_as_in_the_script_that_removes_it(self) -> None:
        self.assertEqual(playtime_tracker.TASK_NAME, "AllyCompanion-Playtime")


if __name__ == "__main__":
    unittest.main()
