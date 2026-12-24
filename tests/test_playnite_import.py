"""Importing play sessions from Playnite's files: nothing invented, nothing counted twice, and questions instead of guesses.

All files here are made up, in the formats that the public source of Playnite and its add-ons writes.
"""

from __future__ import annotations

import csv
import io
import json
import os
import time
import unittest
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion.features import playnite_import as imp
from ally_companion.safety import SafetyViolationError

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc).timestamp()
HERE = {"time_zone": {"csv": "here", "json": "utc"}}
HEADER = ["Name", "Source", "Date session", "Time Played", "Time Played", "PC name", "Avg CPU", "Avg FPS"]
LIBRARY = ["Name", "Added", "Last Played", "Game Id", "Play Count", "Time Played", "PluginId", "Sources", "Id"]
STEAM = "cb91dfc9-b977-43bf-8e70-55f46e410fab"
INSTALLED = [
    {"store": "steam", "id": "1145360", "name": "Hades"},
    {"store": "steam", "id": "413150", "name": "Stardew Valley"},
    {"store": "xbox", "id": "Halo Infinite", "name": "Halo Infinite"},
]


class _Berlin(tzinfo):
    """The clock of these tests, also on Windows, where Python has no list of time zones."""

    def utcoffset(self, moment: datetime | None) -> timedelta:
        assert moment is not None
        at = moment.replace(tzinfo=None, fold=0)
        spring, autumn = (at.replace(month=month, day=31, hour=2, minute=0, second=0, microsecond=0) for month in (3, 10))
        spring, autumn = (day - timedelta(days=(day.weekday() + 1) % 7) for day in (spring, autumn))  # the last Sundays
        hour = timedelta(hours=1)
        if spring <= at < spring + hour:  # the hour that does not exist
            return 2 * hour if moment.fold else hour
        if autumn <= at < autumn + hour:  # the hour that comes twice
            return hour if moment.fold else 2 * hour
        return 2 * hour if spring < at < autumn else hour

    def dst(self, moment: datetime | None) -> timedelta:
        return self.utcoffset(moment) - timedelta(hours=1)


_REAL_HERE = imp._here


def setUpModule() -> None:
    clock = mock.patch.object(imp, "_here", lambda date: date.replace(tzinfo=_Berlin()))
    clock.start()
    unittest.addModuleCleanup(clock.stop)


def _utc(*parts: int) -> int:
    return int(datetime(*parts, tzinfo=timezone.utc).timestamp())  # type: ignore[arg-type,misc]


def _csv(header: list[str], *rows: list[Any], separator: str = ";", encoding: str = "utf-8-sig") -> bytes:
    out = io.StringIO()
    csv.writer(out, delimiter=separator).writerows([header, *rows])
    return out.getvalue().encode(encoding)


def _row(name: str = "Hades", day: str = "2026-03-01 20:00:00", seconds: Any = 3600, source: str = "Steam") -> list[Any]:
    clock = f"{int(seconds) // 3600:02}:{int(seconds) // 60 % 60:02}:{int(seconds) % 60:02}" if str(seconds).isdecimal() else ""
    return [name, source, day, seconds, clock, "", 0, 0]


def _json(*items: tuple[Any, Any], name: str = "Hades", game: str = "11111111-aaaa-4bbb-8ccc-000000000001") -> bytes:
    return json.dumps({
        "Items": [
            {"SourceID": "00000000-0000-0000-0000-00000000abcd", "PlatformIDs": [], "GameActionName": "Play", "IdConfiguration": -1,
             "DateSession": day, "ElapsedSeconds": seconds, "Details": []}
            for day, seconds in items
        ],
        "SessionPlaytime": 1, "DateLastRefresh": "2026-03-01T00:00:00Z", "GameExist": True, "Id": game, "Name": name,
    }).encode()


def _preview(*files: bytes, installed: Any = INSTALLED, existing: Any = (), answers: Any = HERE) -> dict[str, Any]:
    return imp.preview([(f"file{i}", data) for i, data in enumerate(files)], installed, existing, answers=answers, now=NOW)


def _reasons(found: dict[str, Any]) -> dict[str, int]:
    return {entry["reason"]: entry["count"] for entry in found["left_out"]}


class GameActivityCsvTests(unittest.TestCase):
    def test_sessions_of_the_export(self) -> None:
        found = _preview(_csv(HEADER, _row(), _row("Stardew Valley", "2026-07-02 23:30:00", 5400)))
        self.assertEqual((found["questions"], found["problems"], found["left_out"]), ([], [], []))
        first, second = found["sessions"]
        self.assertEqual({k: v for k, v in first.items() if k != "id" and k[0] != "_"}, {
            "game": "Hades", "store": "steam", "store_id": "1145360", "start": _utc(2026, 3, 1, 19), "end": _utc(2026, 3, 1, 20),
            "seconds": 3600, "source": "playnite", "utc_offset": 60,
        })
        self.assertEqual((second["start"], second["utc_offset"]), (_utc(2026, 7, 2, 21, 30), 120))
        self.assertEqual(found["summary"], {
            "games": 2, "matched": 2, "unsure": 0, "not_installed": 0, "sessions": 2, "waiting": 0, "left_out": 0,
            "first_day": "2026-03-01", "last_day": "2026-07-03", "hours": 2.5,
        })

    def test_every_way_the_file_can_be_written(self) -> None:
        usual = _preview(_csv(HEADER, _row("Pokémon; \"Röt\"\nX")))["sessions"]
        self.assertEqual(usual[0]["game"], 'Pokémon; "Röt" X')
        for separator in ";,\t|":
            for encoding in ("utf-8", "utf-8-sig", "utf-16", "utf-16-le", "utf-16-be"):
                data = _csv(HEADER, _row("Pokémon; \"Röt\"\nX"), separator=separator, encoding=encoding)
                self.assertEqual(_preview(data)["sessions"], usual, (separator, encoding))
        self.assertEqual(_preview(b"\xef\xbb\xbf" + _csv(HEADER, _row("Pokémon; \"Röt\"\nX")))["sessions"], usual)
        self.assertEqual(_preview(b"sep=,\r\n" + _csv(HEADER, _row("Pokémon; \"Röt\"\nX"), separator=",", encoding="utf-8"))["sessions"], usual)

    def test_other_languages(self) -> None:
        for name, source, day, played in (
            ("Name", "Quelle", "Datum Sitzung", "Zeit gespielt"), ("Nom", "Source", "Date de la session", "Temps de jeu"),
            ("Nombre", "Fuente", "Date session", "Tiempo jugado"), ("Название игры", "Источник", "Дата сессии", "Времени в игре"),
            ("名称", "来源", "会话日期", "游玩时间"), ("タイトル", "ソース", "セッションの日付", "プレイ時間"), ("Nazwa", "Źródło", "Data sesji", "Czas gry"),
        ):
            found = _preview(_csv([name, source, day, played, played, *HEADER[5:]], _row()))
            self.assertEqual((found["questions"], found["summary"]["sessions"]), ([], 1), name)

    def test_only_the_readable_time_was_exported(self) -> None:
        self.assertEqual(_preview(_csv(["Name", "Date session", "Time Played"], ["Hades", "2026-03-01 20:00:00", "03:04:05"]))["sessions"][0]["seconds"], 11045)

    def test_unknown_columns_are_asked_for_and_never_guessed(self) -> None:
        data = _csv(["Navn", "Kilde", "Dato", "Spilletid", "Spilletid", "a", "b", "c"], _row(), _row(day="2026-03-02 20:00:00"))
        found = _preview(data)
        self.assertEqual((found["sessions"], found["games"]), ([], []))
        question = found["questions"][0]
        self.assertEqual((question["kind"], question["file"], question["missing"]), ("columns", "file0", ["name", "session"]))
        self.assertEqual((question["guess"]["name"], question["guess"]["session"], question["guess"]["time"]), (0, 2, 3))
        answered = _preview(data, answers={**HERE, "columns": {"file0": {"name": 0, "session": 2, "time": 3}}})
        self.assertEqual((answered["questions"], answered["summary"]["sessions"]), ([], 2))
        for wrong in ({"name": 99}, {"name": "0"}, {"color": 1}, {"name": True}):
            self.assertEqual(len(_preview(data, answers={"columns": {"file0": wrong}})["problems"]), 1, wrong)

    def test_without_a_time_zone_nothing_is_added_until_it_is_known(self) -> None:
        found = _preview(_csv(HEADER, _row()), answers=None)
        self.assertEqual((found["sessions"], found["summary"]["waiting"]), ([], 1))
        question = found["questions"][0]
        self.assertEqual((question["kind"], question["where"], question["sessions"], question["usual"]), ("time_zone", "csv", 1, "here"))
        self.assertEqual(_preview(_csv(HEADER, _row()), answers={"time_zone": {"csv": "utc"}})["sessions"][0]["start"], _utc(2026, 3, 1, 20))
        for zone in ("Europe/Berlin", "../etc", 7):
            with self.assertRaises(SafetyViolationError):
                _preview(answers={"time_zone": {"csv": zone}})

    def test_day_and_month_are_never_guessed(self) -> None:
        unclear = _csv(HEADER, _row(day="03/04/2026 8:00:00 PM"))
        found = _preview(unclear)
        self.assertEqual((found["sessions"], found["questions"][0]["kind"]), ([], "date_order"))
        for answer, month, day in (("day_first", 4, 3), ("month_first", 3, 4)):
            session = _preview(unclear, answers={"time_zone": {"csv": "utc"}, "date_order": {"file0": answer}})["sessions"][0]
            self.assertEqual(session["start"], _utc(2026, month, day, 20))
        # Another line settles it, and points are only used with the day first.
        settled = _preview(_csv(HEADER, _row(day="03/04/2026 20:00"), _row(day="03/28/2026 20:00")), answers={"time_zone": {"csv": "utc"}})
        self.assertEqual(settled["sessions"][0]["start"], _utc(2026, 3, 4, 20))
        german = _preview(_csv(HEADER, _row(day="03.04.2026 20:00:00")), answers={"time_zone": {"csv": "utc"}})
        self.assertEqual(german["sessions"][0]["start"], _utc(2026, 4, 3, 20))

    def test_the_hour_when_the_clocks_change(self) -> None:
        found = _preview(_csv(
            HEADER, _row(day="2026-03-29 01:30:00"), _row(day="2026-03-29 02:30:00"), _row(day="2026-03-29 03:30:00", seconds=60),
            _row(day="2026-10-25 02:30:00"), _row(day="2026-10-25 03:30:00"),
        ))
        self.assertEqual([s["start"] for s in found["sessions"]], [_utc(2026, 3, 29, 0, 30), _utc(2026, 3, 29, 1, 30), _utc(2026, 10, 25, 2, 30)])
        self.assertEqual(_reasons(found)["clock_change"], 2)

    @unittest.skipUnless(hasattr(time, "tzset"), "needs a time zone that can be changed")
    def test_the_time_zone_of_this_computer(self) -> None:
        before = os.environ.get("TZ")

        def restore() -> None:
            os.environ.pop("TZ", None)
            if before is not None:
                os.environ["TZ"] = before
            time.tzset()

        self.addCleanup(restore)
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        with mock.patch.object(imp, "_here", _REAL_HERE):
            found = _preview(_csv(HEADER, _row(), _row(day="2026-07-01 20:00:00"), _row(day="2026-11-01 01:30:00")))
        self.assertEqual([(s["start"], s["utc_offset"]) for s in found["sessions"]], [(_utc(2026, 3, 2, 1), -300), (_utc(2026, 7, 2, 0), -240)])
        self.assertEqual(_reasons(found), {"clock_change": 1})


class GameActivityJsonTests(unittest.TestCase):
    def test_what_the_date_text_says(self) -> None:
        found = _preview(_json(
            ("2026-03-01T19:00:00.1234567Z", 60), ("2026-03-02T20:00:00+02:00", 60), ("/Date(1772564400000)/", 60), ("/Date(1772650800000+0100)/", 60),
        ), answers=None)
        self.assertEqual(found["questions"], [])
        self.assertEqual([(s["start"], s["utc_offset"]) for s in found["sessions"]],
                         [(_utc(2026, 3, 1, 19), None), (_utc(2026, 3, 2, 18), 120), (1772564400, None), (1772650800, 60)])

    def test_a_date_without_a_zone_is_reported(self) -> None:
        found = _preview(_json(("2026-03-01T19:00:00", 60), ("2026-03-02T19:00:00Z", 60)), answers=None)
        self.assertEqual((len(found["sessions"]), found["summary"]["waiting"]), (1, 1))
        self.assertEqual((found["questions"][0]["where"], found["questions"][0]["usual"]), ("json", "utc"))

    def test_the_json_and_the_csv_of_one_evening_are_one_session(self) -> None:
        both = (_csv(HEADER, _row()), _json(("2026-03-01T19:00:00.9Z", 3600)))
        found = _preview(*both)
        self.assertEqual((len(found["sessions"]), _reasons(found), len(found["games"])), (1, {"double": 1}, 1))
        wrong_zone = _preview(*both, answers={"time_zone": {"csv": "utc"}})
        self.assertEqual((len(wrong_zone["sessions"]), _reasons(wrong_zone)), (1, {"double": 1}))

    def test_a_library_file_gives_the_store_id(self) -> None:
        library = _csv(LIBRARY, ["Hadés (PC)", "", "", "1145360", 3, 7200, STEAM, "Steam", "11111111-AAAA-4bbb-8ccc-000000000001"], separator=",")
        found = _preview(library, _json(("2026-03-01T19:00:00Z", 60), name="Hadés (PC)"))
        self.assertEqual([(g["match"], g["sessions"], g["total_seconds"]) for g in found["games"]], [("store_id", 1, 7200)])
        self.assertEqual(found["sessions"][0]["store_id"], "1145360")


class LibraryTests(unittest.TestCase):
    def test_totals_never_become_sessions(self) -> None:
        found = _preview(_csv(
            LIBRARY, ["Hades", "01/02/2026 10:00:00", "23.05.2026 21:15:00", "1145360", "12", "360000", STEAM, "Steam", "a"],
            ["Unplayed", "", "", "77", "0", "0", STEAM, "Steam", "b"], separator=",",
        ))
        self.assertEqual((found["sessions"], found["questions"], found["summary"]["hours"]), ([], [], 0.0))
        self.assertEqual([(g["total_seconds"], g["play_count"], g["last_activity"], g["match"]) for g in found["games"]],
                         [(360000, 12, "2026-05-23T21:15:00", "store_id"), (None, None, None, "not_installed")])
        out = imp.choose(found, {}, [])
        self.assertEqual(out["sessions"], [])
        self.assertEqual(out["totals"], [{
            "game": "Hades", "store": "steam", "store_id": "1145360", "seconds": 360000, "play_count": 12,
            "last_activity": "2026-05-23T21:15:00", "source": "playnite",
        }])

    def test_two_games_whose_names_differ_only_in_case(self) -> None:
        library = _csv(LIBRARY, ["DOOM", "", "", "379720", "", "7200", STEAM, "Steam", "aaaaaaaa-0000-4000-8000-000000000001"],
                       ["Doom", "", "", "2280", "", "3600", STEAM, "Steam", "aaaaaaaa-0000-4000-8000-000000000002"], separator=",")
        new = _json(("2026-03-01T19:00:00Z", 3600), name="DOOM", game="aaaaaaaa-0000-4000-8000-000000000001")
        old = _json(("2026-03-02T19:00:00Z", 1800), name="Doom", game="aaaaaaaa-0000-4000-8000-000000000002")
        for files in ((library, new, old), (library, _csv(HEADER, _row("DOOM"), _row("Doom", "2026-03-02 20:00:00", 1800)))):
            found = _preview(*files, installed=[])
            out = imp.choose(found, {}, [])
            self.assertEqual([(s["game"], s["store_id"], s["seconds"]) for s in out["sessions"]], [("DOOM", "379720", 3600), ("Doom", "2280", 1800)])
            self.assertEqual({(t["store_id"], t["seconds"]) for t in out["totals"]}, {("379720", 7200), ("2280", 3600)})
        found = _preview(new, old, installed=[])  # without the library their own ids tell them apart
        self.assertEqual([(g["name"], g["seconds"]) for g in found["games"]], [("DOOM", 3600), ("Doom", 1800)])
        self.assertEqual(len(_preview(library, new, installed=[])["games"]), 2)

    def test_many_sessions_of_the_same_length_are_quick(self) -> None:
        rows = [_row(day=f"2025-{1 + n // 28 % 12:02}-{1 + n % 28:02} {n // 336:02}:00:00", seconds=60) for n in range(6000)]
        began = time.monotonic()
        self.assertGreater(_preview(_csv(HEADER, *rows))["summary"]["sessions"], 5000)
        self.assertLess(time.monotonic() - began, 5)

    def test_playing_time_as_text(self) -> None:
        for text, seconds in (
            ("3600", 3600), ("3600,0", 3600), ("90.5", 90), ("100:00:05", 360005), ("1.02:03:04", 93784), ("5h 30m", 19800), ("2,5 Stunden", 9000),
            ("1 heure 5 min", 3900), ("0", None), ("", None), ("3.600", None), ("12:30", None), ("5 parsecs", None), ("9" * 30, None), ("-5", None),
        ):
            found = _preview(_csv(["Name", "Time Played"], ["Hades", text], ["x", "1"]))
            self.assertEqual(next(g for g in found["games"] if g["name"] == "Hades")["total_seconds"], seconds, text)

    def test_a_game_listed_twice_shows_the_larger_total_and_not_the_sum(self) -> None:
        found = _preview(_csv(["Name", "Sources", "Time Played"], ["Hades", "Steam", 50], ["HADES", "Steam", 70], ["Hades", "Steam", 60], ["Hades", "GOG", 5]))
        self.assertEqual(sorted((g["store"], g["total_seconds"], g["match"]) for g in found["games"]), [("gog", 5, "unsure"), ("steam", 70, "name")])


class MatchTests(unittest.TestCase):
    def _match(self, name: str, source: str = "", installed: Any = INSTALLED) -> tuple[str, str]:
        game = _preview(_csv(HEADER, _row(name, source=source)), installed=installed)["games"][0]
        return game["match"], (game["installed"] or {}).get("key", "")

    def test_exact_then_cleaned_then_unsure(self) -> None:
        self.assertEqual(self._match("Hades"), ("name", "steam:1145360"))
        self.assertEqual(self._match("HADES™"), ("clean_name", "steam:1145360"))
        self.assertEqual(self._match("Halo®  Infinite", "Xbox"), ("clean_name", "xbox:Halo Infinite"))
        self.assertEqual(self._match("Hades Deluxe Edition"), ("unsure", ""))
        self.assertEqual(self._match("Hades", "GOG"), ("unsure", ""))
        self.assertEqual(self._match("Hades II"), ("not_installed", ""))
        self.assertEqual(self._match("™"), ("not_installed", ""))
        twice = [*INSTALLED, {"store": "epic", "id": "Min", "name": "Hades"}]
        self.assertEqual(self._match("Hades", installed=twice), ("unsure", ""))
        self.assertEqual(self._match("Hades", "Epic", twice), ("name", "epic:Min"))

    def test_the_store_id_goes_before_the_name(self) -> None:
        def game(name: str, store_id: str) -> dict[str, Any]:
            return _preview(_csv(LIBRARY, [name, "", "", store_id, 1, 50, STEAM, "", "a"]))["games"][0]

        self.assertEqual(game("Another name", "1145360")["match"], "store_id")
        self.assertEqual(game("Hades", "999")["match"], "unsure")

    def test_choices(self) -> None:
        found = _preview(_csv(HEADER, _row("Hades Deluxe Edition"), _row("Celeste", "2026-03-05 20:00:00")))
        key = next(g["key"] for g in found["games"] if g["match"] == "unsure")
        undecided = imp.choose(found, None, [])
        self.assertEqual(([s["game"] for s in undecided["sessions"]], undecided["undecided"]), (["Celeste"], [{"key": key, "name": "Hades Deluxe Edition"}]))
        joined = imp.choose(found, {key: "steam:1145360"}, [])["sessions"][0]
        self.assertEqual((joined["game"], joined["store_id"]), ("Hades", "1145360"))
        self.assertFalse([k for k in joined if k.startswith("_")])
        self.assertEqual(imp.choose(found, {key: "own"}, [])["sessions"][0]["game"], "Hades Deluxe Edition")
        self.assertEqual(len(imp.choose(found, {key: "skip"}, [])["sessions"]), 1)
        for wrong in ({key: "steam:413150"}, {"nobody": "skip"}):
            with self.assertRaises(SafetyViolationError):
                imp.choose(found, wrong, [])


class NothingTwiceTests(unittest.TestCase):
    FILE = _csv(HEADER, _row(), _row(day="2026-03-02 20:00:00"), _row("Celeste", "2026-03-03 20:00:00"))

    def test_importing_twice_adds_nothing(self) -> None:
        added = imp.choose(_preview(self.FILE), {}, [])["sessions"]
        self.assertEqual((len(added), len({s["id"] for s in added})), (3, 3))
        again = _preview(self.FILE, existing=added)
        self.assertEqual((again["sessions"], _reasons(again)), ([], {"double": 3}))
        # Also with the games no longer installed, from the other file, or with another answer about the time zone.
        for other in (
            _preview(self.FILE, existing=added, installed=[]),
            _preview(_json(("2026-03-01T19:00:00.5Z", 3600)), existing=added),
            _preview(self.FILE, existing=added, answers={"time_zone": {"csv": "utc"}}),
        ):
            self.assertEqual((other["sessions"], set(_reasons(other))), ([], {"double"}))
        # A preview that was left open meanwhile.
        self.assertEqual(imp.choose(_preview(self.FILE), {}, added)["sessions"], [])

    def test_ids_never_change(self) -> None:
        # A changed id would import everything a second time.
        expected = "082cfe6cfd48aae4f4cdd0d6"
        self.assertEqual(_preview(_csv(HEADER, _row()))["sessions"][0]["id"], expected)
        self.assertEqual(_preview(_csv(HEADER, _row(" HADES ")))["sessions"][0]["id"], expected)

    def test_sessions_the_app_recorded_itself(self) -> None:
        start = _utc(2026, 3, 1, 19)
        own = {"id": "t1", "game": "hades™", "store": "steam", "store_id": "1145360", "start": start + 30, "end": start + 3590, "seconds": 3560}
        found = _preview(self.FILE, existing=[own])
        self.assertEqual((len(found["sessions"]), _reasons(found)), (2, {"overlap": 1}))
        for harmless in ({"game": "Celeste", "store_id": "9"}, {"start": start + 3600, "end": start + 7200}, {"start": start - 60, "end": start + 1}):
            self.assertEqual(len(_preview(self.FILE, existing=[{**own, **harmless}])["sessions"]), 3, harmless)
        as_text = {**own, "start": "2026-03-01T19:00:30Z", "end": "2026-03-01T19:59:00Z"}
        self.assertEqual(_reasons(_preview(self.FILE, existing=[as_text])), {"overlap": 1})

    def test_a_long_session_before_short_ones_is_still_seen(self) -> None:
        start = _utc(2026, 3, 1, 12)
        own = [{"id": str(i), "game": "Hades", "store": "", "store_id": "", "start": start + a, "end": start + b, "seconds": b - a}
               for i, (a, b) in enumerate(((0, 40000), (100, 200), (300, 400)))]
        self.assertEqual(_reasons(_preview(self.FILE, existing=own)), {"overlap": 1})

    def test_overlapping_sessions_in_the_file_count_once(self) -> None:
        found = _preview(_csv(HEADER, _row(), _row(day="2026-03-01 20:10:00", seconds=100), _row(), _row("Celeste", "2026-03-01 20:10:00")))
        self.assertEqual((len(found["sessions"]), _reasons(found)), (2, {"overlap": 1, "double": 1}))


class BadDataTests(unittest.TestCase):
    def test_impossible_sessions_are_left_out_with_a_reason(self) -> None:
        days = iter(range(1, 28))
        rows = [_row(day=f"2026-03-{next(days):02} 20:00:00", seconds=s) for s in (0, -5, 86401, "9" * 25, "abc", "1.234", 86400)]
        found = _preview(_csv(HEADER, *rows, _row(day="2027-01-01 00:00:00"), _row(day="0001-01-01 00:00:00"), _row(day="soon")))
        self.assertEqual(_reasons(found), {"zero": 1, "negative": 1, "no_time": 2, "too_long": 2, "future": 1, "unclear_date": 2})
        self.assertEqual([s["seconds"] for s in found["sessions"]], [86400])
        self.assertEqual(found["left_out"][0]["examples"], [{"game": "Hades", "when": "2026-03-01 20:00:00"}])
        json_ones = _preview(_json(("2026-03-01T19:00:00Z", 2**64), ("2026-03-02T19:00:00Z", True), ("0001-01-01T00:00:00Z", 5), (None, 5), ("2026-03-03T19:00:00Z", -1)))
        self.assertEqual((json_ones["sessions"], _reasons(json_ones)), ([], {"too_long": 1, "no_time": 1, "unclear_date": 2, "negative": 1}))

    def test_damaged_files_are_named_and_the_others_still_work(self) -> None:
        good = _csv(HEADER, _row())
        old_text = _csv(HEADER, _row("Pokémon"), encoding="cp1252")
        bad = (b"", b"  \n", b"{\"Items\": [", b"[" * 100_000, b"{\"a\": 1}", b"[1]", old_text, b"\xff\xfea", b"\x89PNG\r\n\x1a\n\0\0\0", b"hello")
        found = _preview(*bad, good)
        self.assertEqual([p["file"] for p in found["problems"]], [f"file{i}" for i in range(len(bad))])
        self.assertEqual(found["summary"]["sessions"], 1)
        torn = _preview(good + b"Hades;Steam;2026-0")
        self.assertEqual((torn["summary"]["sessions"], _reasons(torn)), (1, {"damaged": 1}))
        self.assertEqual(_reasons(_preview(b'{"Name": "Hades", "Items": [5, null, {}]}')), {"unclear_date": 1, "damaged": 2})

    def test_names_are_only_text(self) -> None:
        name = '=HYPERLINK("http://x")'
        self.assertEqual(_preview(_csv(HEADER, _row(name)))["games"][0]["name"], name)
        found = _preview(_json(("2026-03-01T19:00:00Z", 60), name="Ha\x00d\x1b\u202ees\ud800\nII" + "x" * 5000))
        self.assertEqual(found["games"][0]["name"][:10], "Ha d es II")
        self.assertEqual(len(found["games"][0]["name"]), 200)
        json.dumps(found, ensure_ascii=False).encode()

    def test_limits(self) -> None:
        good = _csv(HEADER, _row(), _row(day="2026-03-02 20:00:00"))
        for limit, value in (("MAX_ROWS", 1), ("MAX_FILE_BYTES", 10)):
            with mock.patch.object(imp, limit, value):
                found = _preview(good)
                self.assertEqual((found["sessions"], len(found["problems"])), ([], 1), limit)
        for limit, value in (("MAX_FILES", 1), ("MAX_ALL_BYTES", len(good) + 1), ("MAX_ROWS", 3)):
            with mock.patch.object(imp, limit, value), self.assertRaises(SafetyViolationError):
                _preview(good, good)
        csv.field_size_limit(131072)
        found = _preview(_csv(["Name", "Description", "Time Played"], ["Hades", "x" * 300_000, 5], ["b", "", 5]))
        self.assertEqual((found["summary"]["games"], csv.field_size_limit()), (2, 131072))

    def test_files_with_the_same_name_are_told_apart(self) -> None:
        data = _csv(["Navn", "Dato", "Tid"], ["Hades", "2026-03-01 20:00:00", "01:00:00"])
        found = imp.preview([("a.csv", data), ("a.csv", data)], [], [], now=NOW)
        self.assertEqual([q["file"] for q in found["questions"]], ["a.csv", "a.csv (2)"])

    def test_the_page_gets_no_single_sessions(self) -> None:
        self.assertNotIn("sessions", imp.for_display(_preview(_csv(HEADER, _row()))))

    def test_messages_are_plain_and_nothing_is_written(self) -> None:
        source = Path(imp.__file__).read_text(encoding="utf-8")
        self.assertNotIn("\u2014", source)
        for word in ("open(", "write_text", "sqlite", "subprocess", "urlopen", "unlink"):
            self.assertNotIn(word, source)


if __name__ == "__main__":
    unittest.main()
