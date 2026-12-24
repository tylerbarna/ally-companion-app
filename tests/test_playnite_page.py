"""Importing from Playnite in the app: files, questions, one click, and one click to undo it. All files here are made up."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from threading import Thread
from typing import Any
from unittest import mock

from ally_companion.features import playnite_store
from ally_companion.features.cleanup import game_facts
from ally_companion.safety import SafetyViolationError
from ally_companion.web.server import create_server
from tests.test_playnite_import import HEADER, LIBRARY, STEAM, _csv, _json, _row

INSTALLED = [
    {"store": "steam", "id": "1145360", "name": "Hades", "drive": "C", "size_bytes": 5},
    {"store": "steam", "id": "7", "name": "Oak Deluxe Edition", "drive": "C", "size_bytes": 5},
]
HERE = {"time_zone": {"csv": "utc", "json": "utc"}}


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.where = {"config_directory": Path(tmp.name)}
        self.session = {"id": "a", "game": "Oak", "store": "", "store_id": "", "start": 1_700_000_000, "end": 1_700_000_600, "seconds": 600, "source": "playnite", "utc_offset": 60}

    def test_one_import_goes_as_a_whole_and_the_others_stay(self) -> None:
        first = playnite_store.add_import([self.session], [], at=5, **self.where)
        second = playnite_store.add_import([{**self.session, "id": "b"}], [{"game": "Oak", "seconds": 9}], at=6, **self.where)
        self.assertEqual([(i["id"], [s["id"] for s in i["sessions"]], len(i["totals"])) for i in playnite_store.list_imports(**self.where)],
                         [(first, ["a"], 0), (second, ["b"], 1)])
        self.assertTrue(playnite_store.undo_import(first, **self.where))
        self.assertFalse(playnite_store.undo_import(first, **self.where))
        self.assertEqual([i["id"] for i in playnite_store.list_imports(**self.where)], [second])

    def test_a_damaged_or_newer_file_is_never_written_over(self) -> None:
        playnite_store.add_import([self.session], [], at=5, **self.where)
        [path] = self.where["config_directory"].rglob("playnite.json")
        whole = json.loads(path.read_text())["imports"][0]
        broken = [{**whole, "sessions": None}, {**whole, "sessions": [1]}, {k: v for k, v in whole.items() if k != "at"},
                  {**whole, "totals": ["x"]}, {**whole, "id": ""}, "x"]
        for text in ("{", "[]", '{"format": 1}', '{"format": 2, "imports": []}',
                     *(json.dumps({"format": 1, "imports": [whole, one]}) for one in broken)):
            path.write_text(text)
            for work in (lambda: playnite_store.list_imports(**self.where), lambda: playnite_store.undo_import("x", **self.where),
                         lambda: playnite_store.add_import([self.session], [], at=5, **self.where)):
                with self.subTest(text=text), self.assertRaises(SafetyViolationError):
                    work()
            self.assertEqual(path.read_text(), text)


class PageTests(unittest.TestCase):
    name = ""

    def start(self, *, demo: bool = False) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "settings"
        env = mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        self.server, self.state = create_server(port=0, demo=demo)
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.state.cleanup)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        if not demo:
            self.state.config.host = "192.0.2.7"
            self.state._cached_overview = {"all_games": INSTALLED}

    def add(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        return self.ask("/api/playnite/add", {"name": self.name, **body})

    def begin(self, *files: bytes) -> str:
        code, out = self.ask("/api/playnite/start", {})
        self.assertEqual(code, 200)
        self.name = out["name"]
        for n, data in enumerate(files):
            self.assertEqual(self.ask("/api/playnite/file", data, name=f"../Ünfile {n}.csv")[0], 200)
        return self.name

    def ask(self, path: str, body: dict[str, Any] | bytes | None = None, name: str = "") -> tuple[int, dict[str, Any]]:
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        headers = {"X-Ally-Token": self.state.token, "Content-Type": "application/json", "X-File-Name": urllib.parse.quote(name), "X-Import-Name": self.name}
        req = urllib.request.Request(f"http://127.0.0.1:{self.state.port}{path}", data=data, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def look(self, *files: bytes, answers: Any = HERE) -> dict[str, Any]:
        name = self.begin(*files)
        code, out = self.ask("/api/playnite/look", {"name": name, "answers": answers})
        self.assertEqual(code, 200, out)
        self.assertNotIn("sessions", out)
        return out

    def hours(self) -> dict[str, int]:
        stats = self.ask("/api/playtime?preset=all")[1]["stats"]
        return {g["game"]: g["seconds"] for g in stats["games"]} if stats else {}

    def test_from_the_files_to_the_charts_and_back(self) -> None:
        self.start()
        evening = _csv(HEADER, _row(), _row(day="2026-03-02 20:00:00", seconds=1800), _row("Elm", "2026-03-03 20:00:00", 60, ""))
        found = self.look(evening, answers=None)
        self.assertEqual([q["kind"] for q in found["questions"]], ["time_zone"])
        self.assertEqual(self.add({})[1]["error"], "Answer the questions about the files first.")
        self.assertEqual(self.hours(), {})
        found = self.look(evening)
        self.assertEqual((found["questions"], found["summary"]["sessions"]), ([], 3))
        self.assertEqual(self.hours(), {})  # looking adds nothing
        out = self.add({})[1]
        self.assertEqual((out["added"], out["imports"][0]["sessions"], out["imports"][0]["games"]), (3, 3, 2))
        self.assertEqual(self.hours(), {"Hades": 5400, "Elm": 60})
        self.assertIs(self.ask("/api/playtime?preset=all")[1]["imported"], True)
        self.assertIs(self.ask("/api/playtime?preset=custom&start=2026-03-05&end=2026-03-09")[1]["imported"], False)
        with mock.patch("ally_companion.web.server.read_steam_times", return_value=None), mock.patch(
            "ally_companion.web.server.list_save_snapshots", return_value={"ok": False}
        ):
            self.assertEqual(self.ask("/api/storage/facts")[1]["games"]["steam:1145360:C"]["play_seconds"], 5400)

        self.assertEqual(self.look(evening)["summary"]["sessions"], 0)  # the same files bring nothing twice
        self.assertEqual(self.add({})[1]["error"], "There is nothing new in these files.")
        self.assertEqual(self.ask("/api/playnite/undo", {"id": out["imports"][0]["id"]})[1]["imports"], [])
        self.assertEqual(self.hours(), {})
        self.assertEqual(self.look(evening)["summary"]["sessions"], 3)
        self.ask("/api/playnite/start", {})
        self.assertEqual([p for p in self.state.get_staging_root().glob("playnite_*")], [])

    def test_totals_show_in_the_games_list_only(self) -> None:
        self.start()
        self.look(_csv(LIBRARY, ["Hades", "", "2026-02-01 10:00:00", "1145360", 3, 7200, STEAM, "Steam", "x"], separator=","))
        out = self.add({})[1]
        self.assertEqual(out["added"], 0)
        self.assertEqual(self.hours(), {})
        with mock.patch("ally_companion.web.server.read_steam_times", return_value={"accounts": [{"1145360": [None, "60"]}]}), mock.patch(
            "ally_companion.web.server.list_save_snapshots", return_value={"ok": False}
        ):
            row = self.ask("/api/storage/facts")[1]["games"]["steam:1145360:C"]
        self.assertEqual((row["play_seconds"], row["play_seconds_from"], row["last_played_from"]), (7200, "playnite", ""))
        self.assertIsNone(row["last_played"])  # it may have been played since, without Playnite or while nothing was counted

    def test_an_evening_the_handheld_tells_later_is_not_counted_twice(self) -> None:
        self.start()
        self.look(_csv(HEADER, _row(), _row(day="2026-03-02 20:00:00", seconds=1800)))
        self.assertEqual(self.add({})[1]["added"], 2)
        self.assertEqual(self.hours(), {"Hades": 5400})
        [first, _] = playnite_store.list_imports(cfg=self.state.config)[0]["sessions"]
        counted = {**first, "id": "t1", "source": "tracker", "start": first["start"] + 5, "end": first["end"] - 5, "seconds": 3560}
        copy = {"sessions": [counted], "tracked": [], "playing": [], "fetched_at": 1, "damaged": 0, "from_copy": True}
        importer = self.state.playnite
        for _ in range(2):
            both = importer.sessions(self.state.config, copy["sessions"])
            self.assertEqual([(s["source"], s["seconds"]) for s in both], [("tracker", 3560), ("playnite", 1800)])
        row = game_facts(INSTALLED, sessions=both)["games"]["steam:1145360:C"]
        self.assertEqual((row["play_seconds"], row["play_seconds_from"]), (5360, "both"))
        self.assertEqual(game_facts(INSTALLED, sessions=both[1:])["games"]["steam:1145360:C"]["play_seconds_from"], "playnite")

    def test_a_second_window_never_changes_what_is_confirmed(self) -> None:
        self.start()
        self.look(_csv(HEADER, _row()))
        first = self.name
        self.look(_csv(HEADER, _row("Elm", "2026-03-03 20:00:00", 60, "")))
        second, self.name = self.name, first
        again = "Choose the files from Playnite again."
        self.assertEqual(self.add({})[1]["error"], again)
        self.assertEqual(self.ask("/api/playnite/file", b"x", name="a.csv")[1]["error"], again)
        self.assertEqual(self.ask("/api/playnite/leave", {"name": first})[0], 200)  # closing the first one leaves the second alone
        self.assertEqual(self.hours(), {})
        self.name = second
        self.assertEqual(self.add({})[1]["added"], 1)
        self.assertEqual(self.hours(), {"Elm": 60})
        self.name = ""
        self.assertEqual(self.add({})[1]["error"], again)
        self.assertEqual(self.ask("/api/playnite/file", b"x", name="a.csv")[1]["error"], again)

    def test_a_file_that_arrives_after_closing_is_not_kept(self) -> None:
        self.start()
        importer = self.state.playnite
        place = importer.place_for_file(self.begin())
        self.assertNotEqual(place, importer.place_for_file(self.name))
        importer.leave(self.name)
        place.parent.mkdir(exist_ok=True)
        place.write_text("late")
        with self.assertRaises(SafetyViolationError):
            importer.took("a.csv", place)
        self.assertEqual(list(self.state.get_staging_root().glob("playnite_*")), [])
        with mock.patch("ally_companion.web.playnite.MAX_ALL_BYTES", 5):
            self.begin(b"1234")
            self.assertIn("too large", self.ask("/api/playnite/file", b"5678", name="b.csv")[1]["error"])

    def test_without_the_list_of_games_nothing_is_matched(self) -> None:
        self.start()
        self.state._cached_overview = {}
        self.begin(_csv(HEADER, _row()))
        with mock.patch("ally_companion.web.server.AllyCompanionHandler._last_known_overview", return_value={}):
            code, out = self.ask("/api/playnite/look", {"name": self.name, "answers": HERE})
        self.assertEqual(code, 400)
        self.assertIn("Choose Refresh", out["error"])

    def test_a_game_that_could_be_another_one_is_asked_about(self) -> None:
        self.start()
        found = self.look(_csv(HEADER, _row("Oak", source="")))
        [game] = found["games"]
        self.assertEqual(game["match"], "unsure")
        self.assertEqual(self.add({})[1]["error"], "Choose first which game Oak is.")
        self.assertEqual(self.add({"choices": {game["key"]: "nonsense"}})[0], 400)
        self.add({"choices": {game["key"]: "steam:7"}})
        self.assertEqual(self.hours(), {"Oak Deluxe Edition": 3600})

    def test_another_handheld_does_not_get_the_files_of_the_last(self) -> None:
        self.start()
        self.look(_csv(HEADER, _row()))
        self.state.config.host = "192.0.2.8"
        self.state.config.active_device_id = "other"
        for path in ("look", "add"):
            self.assertEqual(self.ask(f"/api/playnite/{path}", {})[1]["error"], "Choose the files from Playnite again.")

    def test_a_file_that_cannot_be_read_stops_the_import_but_not_the_page(self) -> None:
        self.start()
        self.look(_csv(HEADER, _row()))
        self.add({})
        [path] = self.home.rglob("playnite.json")
        path.write_text("{")
        self.assertEqual(self.ask("/api/playtime?preset=all")[0], 200)
        self.assertEqual(self.ask("/api/playnite/start", {})[0], 400)
        self.assertEqual(path.read_text(), "{")

    def test_preview_mode_reads_the_files_and_writes_nothing(self) -> None:
        self.start(demo=True)
        before = self.hours()
        self.look(_json(("2020-05-01T10:00:00Z", 3600), name="Elm"))
        out = self.add({})[1]
        self.assertEqual(self.hours(), {**before, "Elm": 3600})
        self.assertEqual(self.ask("/api/playnite/undo", {"id": out["imports"][0]["id"]})[1]["imports"], [])
        self.assertEqual(self.hours(), before)
        self.assertEqual(list(self.home.rglob("playnite.json")), [])


if __name__ == "__main__":
    unittest.main()
