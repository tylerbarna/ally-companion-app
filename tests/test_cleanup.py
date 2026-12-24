"""The list that helps decide which games to remove: true numbers, unknown stays unknown, and nothing is changed."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion.features import cleanup
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from tests.test_wave2_storage_saves import _LocalPythonTransport

GIB = 1024**3
NOW = 1_800_000_000
DAY = 86400
_TOOLS: dict[str, Any] = {}
exec(cleanup.STEAM_TIMES_SNIPPET, _TOOLS)  # noqa: S102
read_vdf = _TOOLS["read_vdf"]


def _game(name: str = "Hades", store: str = "steam", game_id: str = "1145360", drive: str = "C", size: Any = 20 * GIB) -> dict[str, Any]:
    return {"store": store, "id": game_id, "name": name, "drive": drive, "install_dir": f"{drive}:\\Games\\{name}", "size_bytes": size}


def _one(game: dict[str, Any] | None = None, **known: Any) -> dict[str, Any]:
    [row] = cleanup.game_facts([game or _game()], now=NOW, **{"backups": {}, **known})["games"].values()
    return row


def _steam(*accounts: dict[str, list[Any]], **more: Any) -> dict[str, Any]:
    return {"accounts": list(accounts), "manifests": {}, "unreadable": 0, **more}


def _scan(state: str, modified: int = NOW - 10 * DAY, name: str = "Hades", scanned_at: int = NOW - DAY) -> dict[str, Any]:
    return {"scanned_at": scanned_at, "games": [{"name": name, "modified": modified, "cloud": {"state": state, "detail": f"Detail {state}."}}]}


def _backup(at: int, single_saves: bool = False, name: str = "Hades") -> dict[str, Any]:
    return {name: {"at": at, "single_saves": single_saves}}


def _localconfig(apps: str, software: str = "Software") -> str:
    return (
        f'"UserLocalConfigStore"\n{{\n\t"friends"\n\t{{\n\t\t"PersonaName"\t\t"A \\"quoted\\" {{ name"\n\t}}\n\t"{software}"\n\t{{\n'
        f'\t\t"Valve"\n\t\t{{\n\t\t\t"Steam"\n\t\t\t{{\n\t\t\t\t"apps"\n\t\t\t\t{{\n{apps}\t\t\t\t}}\n\t\t\t}}\n\t\t}}\n\t}}\n}}\n'
    )


def _app(app_id: str, last: Any, minutes: Any) -> str:
    return (
        f'\t\t\t\t\t"{app_id}"\n\t\t\t\t\t{{\n\t\t\t\t\t\t"LastPlayed"\t\t"{last}"\n\t\t\t\t\t\t"Playtime"\t\t"{minutes}"\n'
        '\t\t\t\t\t\t"cloud"\n\t\t\t\t\t\t{\n\t\t\t\t\t\t\t"last_sync_state"\t\t"synchronized"\n\t\t\t\t\t\t}\n\t\t\t\t\t}\n'
    )


def _apps(tree: dict[str, Any]) -> dict[str, Any]:
    return tree["userlocalconfigstore"]["software"]["valve"]["steam"]["apps"]


class ReadVdfTests(unittest.TestCase):
    def test_nested_blocks_and_escapes(self) -> None:
        tree, whole = read_vdf('\ufeff"A"\n{\n // a note\n "Path" "C:\\\\Games\\\\x" "Say" "\\"hi\\"\\n" "b" { "c" "1" [$WIN32] } }')
        self.assertTrue(whole)
        self.assertEqual(tree, {"a": {"path": "C:\\Games\\x", "say": '"hi"\n', "b": {"c": "1"}}})

    def test_a_file_cut_short_keeps_only_what_was_read_whole(self) -> None:
        text = _localconfig(_app("10", NOW - DAY, 60) + _app("20", NOW - DAY, 12345))
        tree, whole = read_vdf(text[:text.index("12345") + 3])
        self.assertFalse(whole)
        self.assertEqual(_apps(tree)["10"]["playtime"], "60")
        self.assertNotIn("playtime", _apps(tree)["20"])

    def test_damage_never_gives_one_game_the_numbers_of_another(self) -> None:
        good = _localconfig(_app("10", 1, 60) + _app("20", 2, 70))
        for broken in (good.replace('"20"\n', "\n"), good.replace('"20"\n', '"20\n'), good.replace('"10"\n', "\n")):
            tree, whole = read_vdf(broken)
            self.assertFalse(whole)
            for app_id, minutes in (("10", "60"), ("20", "70")):
                self.assertIn(_apps(tree).get(app_id, {}).get("playtime"), (None, minutes))

    def test_nonsense_and_endless_nesting_end_quietly(self) -> None:
        for text in ("}}}}", '"a"', "\0" * 500, '"a" {' * 5000, '"' * 5001, "{" * 50):
            self.assertFalse(read_vdf(text)[1], text[:10])
        self.assertEqual(read_vdf(""), ({}, True))


class ReadSteamTimesTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.steam = Path(folder.name).resolve() / "Steam"
        self.acf = self.steam / "steamapps" / "appmanifest_10.acf"
        self.acf.parent.mkdir(parents=True)
        self.acf.write_text(f'"AppState"\n{{\n\t"appid"\t\t"10"\n\t"LastPlayed"\t\t"{NOW - 5}"\n}}\n', encoding="utf-8")
        self.games = [{**_game("Ten", game_id="10"), "acf_path": str(self.acf)}, _game("Epic one", "epic", "abc")]

    def _account(self, number: str, text: str, encoding: str = "utf-8") -> Path:
        path = self.steam / "userdata" / number / "config" / "localconfig.vdf"
        path.parent.mkdir(parents=True)
        path.write_text(text, encoding=encoding)
        return path

    def _read(self) -> dict[str, Any]:
        return cleanup.read_steam_times(_LocalPythonTransport(), steam_path=str(self.steam), games=self.games)

    def test_reads_every_account_and_changes_nothing(self) -> None:
        self._account("111", _localconfig(_app("10", 5, 60) + _app("999", 6, 1)))
        self._account("222", _localconfig(_app("10", 7, 30), software="software"), "utf-8-sig")
        self._account("0", _localconfig(_app("10", 8, 500)))
        before = {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.steam.rglob("*") if p.is_file()}
        out = self._read()
        self.assertEqual(out["accounts"], [{"10": ["5", "60"]}, {"10": ["7", "30"]}])
        self.assertEqual((out["manifests"], out["unreadable"]), ({"10": str(NOW - 5)}, 0))
        self.assertNotIn("quoted", json.dumps(out))
        self.assertEqual(before, {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in self.steam.rglob("*") if p.is_file()})

    def test_a_damaged_account_is_reported(self) -> None:
        self._account("111", "\0" * 4000)
        self._account("222", _localconfig(_app("10", NOW - DAY, 30)))
        out = self._read()
        self.assertEqual(out["unreadable"], 1)
        self.assertIn("damaged", " ".join(cleanup.game_facts(self.games, steam=out, now=NOW)["notes"]))

    def test_a_file_over_the_limit_is_cut_off_and_reported(self) -> None:
        self._account("111", _localconfig(_app("10", 5, 60)))
        out = _TOOLS["steam_times"](str(self.steam), ["10"], {}, limit=100)
        self.assertEqual((out["accounts"], out["unreadable"]), ([{}], 1))

    def test_no_steam_or_a_lost_connection(self) -> None:
        self.assertEqual(self._read()["accounts"], [])
        self.assertEqual(cleanup.read_steam_times(None, steam_path="", games=self.games)["accounts"], [])  # type: ignore[arg-type]
        lost = mock.Mock(**{"run_python.return_value": CommandResult(1, "", "boom")})
        with self.assertRaises(SafetyViolationError):
            cleanup.read_steam_times(lost, steam_path="x", games=self.games)

    @unittest.skipIf(os.name == "nt", "the test's own Python runs the script")
    def test_the_script_needs_nothing_but_python(self) -> None:
        done = subprocess.run([sys.executable, "-I", "-c", cleanup.STEAM_TIMES_SNIPPET], capture_output=True, check=False)
        self.assertEqual((done.returncode, done.stderr), (0, b""))


class JoinTests(unittest.TestCase):
    def test_what_is_not_known_stays_unknown(self) -> None:
        for steam in (None, _steam(), _steam({"1145360": [None, None]}), _steam({"1145360": ["0", "x"]}), _steam({"1145360": ["86400", "-5"]}),
                      _steam({"1145360": [str(NOW + 9 * DAY), "nan"]}), _steam({"1145360": ["9" * 400, "9" * 400]})):
            row = _one(_game(size=0, drive=""), steam=steam)
            for field in ("last_played", "play_seconds"):
                self.assertIsNone(row[field], (field, steam))
            self.assertEqual((row["save_state"], row["last_played_from"], row["play_seconds_from"]), ("unknown", "", ""))

    def test_steam_saying_zero_minutes_is_not_unknown(self) -> None:
        self.assertEqual(_one(steam=_steam({"1145360": [str(NOW - DAY), "0"]}))["play_seconds"], 0)

    def test_several_accounts_are_joined_and_named(self) -> None:
        steam = _steam({"1145360": [str(NOW - 9 * DAY), "60"]}, {"1145360": [str(NOW - 2 * DAY), "30"]}, {})
        out = cleanup.game_facts([_game()], steam=steam, now=NOW)
        row = out["games"]["steam:1145360:C"]
        self.assertEqual((row["last_played"], row["play_seconds"]), (NOW - 2 * DAY, 90 * 60))
        self.assertIn("3 Steam accounts", out["notes"][0])
        self.assertEqual(cleanup.game_facts([_game()], steam=_steam({}), now=NOW)["notes"], [])

    def test_the_manifest_can_know_a_later_day(self) -> None:
        row = _one(steam=_steam({"1145360": [str(NOW - 9 * DAY), "60"]}, manifests={"1145360": str(NOW - DAY)}))
        self.assertEqual(row["last_played"], NOW - DAY)

    def test_the_tracker_and_steam_are_never_added_up(self) -> None:
        def played(seconds: int, **who: str) -> dict[str, Any]:
            return {"game": "Hades", "store": "steam", "store_id": "1145360", "start": NOW - DAY, "end": NOW - DAY + seconds, "seconds": seconds, **who}

        steam = _steam({"1145360": [str(NOW - 9 * DAY), "60"]})
        less = _one(steam=steam, sessions=[played(600), played(300)], tracked=[[NOW - 9 * DAY, NOW]])
        self.assertEqual((less["play_seconds"], less["play_seconds_from"], less["last_played_from"]), (3600, "steam", "tracker"))
        more = _one(steam=steam, sessions=[played(7200)])
        self.assertEqual((more["play_seconds"], more["play_seconds_from"]), (7200, "tracker"))
        xbox = _one(_game("Halo Infinite", "xbox", "Halo Infinite"), tracked=[[NOW - 9 * DAY, NOW]], sessions=[played(500, game="Halo™ Infinite", store="xbox", store_id="9PP5G1F0C2B6")])
        self.assertEqual((xbox["play_seconds"], xbox["last_played"]), (500, NOW - DAY + 500))

    def test_a_session_that_fits_two_games_or_another_one_counts_for_neither(self) -> None:
        both = [_game(), _game(store="epic", game_id="Min")]
        session = {"game": "Hades", "store": "", "store_id": "", "start": NOW - 50, "end": NOW, "seconds": 50}
        for row in cleanup.game_facts(both, sessions=[session], now=NOW)["games"].values():
            self.assertIsNone(row["play_seconds"])
        self.assertIsNone(_one(sessions=[{**session, "store": "steam", "store_id": "7"}])["play_seconds"])

    def test_iso_times_are_understood_only_with_a_time_zone(self) -> None:
        session = {"game": "Hades", "store": "steam", "store_id": "1145360", "seconds": 60, "start": "2026-01-02T03:04:05"}
        self.assertEqual(_one(sessions=[{**session, "end": "2026-01-02T03:04:05Z"}], tracked=[[0, NOW]])["last_played"], 1767323045)
        self.assertIsNone(_one(sessions=[{**session, "end": "2026-01-02T03:04:05"}])["last_played"])


class SaveStateTests(unittest.TestCase):
    def _state(self, **known: Any) -> tuple[str, str]:
        row = _one(**known)
        return row["save_state"], row["save_detail"]

    def test_each_state(self) -> None:
        self.assertEqual(self._state(scan=_scan("steam")), ("cloud", "Detail steam."))
        self.assertEqual(self._state(scan=_scan("none"), backups=_backup(NOW - DAY))[0], "backed_up")
        self.assertEqual(self._state(scan=_scan("none")), ("neither", "Detail none."))
        self.assertEqual(self._state(scan=_scan("part"))[0], "neither")
        self.assertEqual(self._state(), ("unknown", "The saves have not been checked yet."))
        self.assertEqual(self._state(scan=_scan("none", name="Celeste")), ("unknown", "No saves were found for this game."))

    def test_backups_that_could_not_be_read_are_not_taken_for_none(self) -> None:
        self.assertEqual(self._state(scan=_scan("none"), backups=None), ("unknown", "Your backups could not be read."))
        self.assertEqual(self._state(scan=_scan("steam"), backups=None)[0], "cloud")

    def test_the_name_the_saves_are_listed_under_is_kept(self) -> None:
        self.assertEqual(_one(_game("HADES™"), scan=_scan("none"))["save_name"], "Hades")
        self.assertEqual(_one(scan=_scan("none", name="Celeste"))["save_name"], "")

    def test_an_older_or_partial_backup_is_not_called_safe(self) -> None:
        self.assertEqual(self._state(scan=_scan("old"), backups=_backup(NOW - 20 * DAY)), ("neither", "Your backup is older than the newest saves."))
        self.assertEqual(self._state(scan=_scan("none"), backups=_backup(NOW, single_saves=True))[0], "neither")
        steam = _steam({"1145360": [str(NOW - 2 * DAY), "60"]})
        self.assertEqual(self._state(steam=steam, backups=_backup(NOW - 3 * DAY)), ("unknown", "You have played since the last backup."))

    def test_without_a_last_day_only_a_look_from_today_calls_saves_safe(self) -> None:
        for state, backups in (("none", _backup(NOW - 80 * DAY)), ("steam", {}), ("xbox", {})):
            old = _scan(state, modified=NOW - 100 * DAY, scanned_at=NOW - 90 * DAY)
            self.assertEqual(self._state(scan=old, backups=backups)[0], "unknown")
            fresh = _scan(state, modified=NOW - 100 * DAY, scanned_at=NOW - DAY // 2)
            self.assertIn(self._state(scan=fresh, backups=backups)[0], ("cloud", "backed_up"))
            known = _steam({"1145360": [str(NOW - 95 * DAY), "60"]})
            self.assertIn(self._state(scan=old, backups=backups, steam=known)[0], ("cloud", "backed_up"))
        self.assertEqual(self._state(backups=_backup(NOW - 400 * DAY))[0], "unknown")

    def test_a_counted_day_is_the_last_one_only_if_counting_never_stopped(self) -> None:
        end = NOW - 200 * DAY
        session = {"game": "Hades", "store": "epic", "store_id": "Min", "start": end - 60, "end": end, "seconds": 60}
        known = {"game": _game(store="epic", game_id="Min"), "sessions": [session], "backups": _backup(NOW - 150 * DAY),
                 "scan": _scan("none", modified=end, scanned_at=NOW - 150 * DAY)}
        for tracked in ([], [[end - DAY, end + DAY]], [[end - DAY, end + DAY], [NOW - DAY, NOW]], [[end + 1, NOW]], [[end - DAY, NOW - DAY]]):
            row = _one(**known, tracked=tracked)
            self.assertEqual((row["last_played"], row["last_played_from"], row["save_state"], row["play_seconds"]), (None, "", "unknown", 60), tracked)
        row = _one(**known, tracked=[[end - DAY, NOW - 300]])
        self.assertEqual((row["last_played"], row["last_played_from"], row["save_state"]), (end, "tracker", "backed_up"))

    def test_an_imported_day_is_the_last_one_only_if_counted_since(self) -> None:
        day = datetime.fromtimestamp(NOW - 200 * DAY, timezone.utc).astimezone().replace(tzinfo=None).isoformat()  # local time
        known = {"game": _game(store="epic", game_id="Min"), "backups": _backup(NOW - 150 * DAY),
                 "totals": [{"game": "Hades", "store": "epic", "store_id": "Min", "seconds": 60, "last_activity": day}]}
        row = _one(**known, tracked=[[NOW - 30 * DAY, NOW]])
        self.assertEqual((row["last_played"], row["save_state"], row["play_seconds"]), (None, "unknown", 60))
        row = _one(**known, tracked=[[NOW - 300 * DAY, NOW]])
        self.assertEqual((row["last_played"], row["last_played_from"], row["save_state"]), (NOW - 200 * DAY, "playnite", "backed_up"))

    def test_a_game_played_later_than_steam_knows_may_have_been_played_since(self) -> None:
        steam = _steam({"1145360": [str(NOW - 200 * DAY), "60"]})
        session = {"game": "Hades", "store": "steam", "store_id": "1145360", "seconds": 600}
        for ago, shown in ((50 * DAY, None), (200 * DAY - 7200, NOW - 200 * DAY + 7200)):
            row = _one(steam=steam, sessions=[{**session, "start": NOW - ago - 600, "end": NOW - ago}],
                       scan=_scan("steam", modified=NOW - 300 * DAY, scanned_at=NOW - 40 * DAY))
            self.assertEqual((row["last_played"], row["save_state"]), (shown, "cloud" if shown else "unknown"))

    def test_settings_online_are_not_the_saves(self) -> None:
        for mark, word in (("settings_only", "settings"), ("registry", "registry")):
            scan = _scan("steam")
            scan["games"][0][mark] = True
            state, why = self._state(scan=scan)
            self.assertEqual(state, "neither")
            self.assertIn(word, why)
            self.assertEqual(self._state(scan=scan, backups=_backup(NOW))[0], "backed_up")

    def test_playing_after_the_check_makes_the_check_too_old(self) -> None:
        steam = _steam({"1145360": [str(NOW - 60), "60"]})
        self.assertEqual(self._state(steam=steam, scan=_scan("steam"))[0], "unknown")
        self.assertEqual(self._state(steam=steam, scan=_scan("steam"), backups=_backup(NOW))[0], "backed_up")

    def test_names_that_differ_in_signs_still_match_but_never_two_at_once(self) -> None:
        self.assertEqual(self._state(game=_game("HADES™"), scan=_scan("steam"))[0], "cloud")
        two = _scan("steam")
        two["games"].append({**two["games"][0], "name": "Hades®"})
        self.assertEqual(self._state(game=_game("HADES"), scan=two)[0], "unknown")


class SafetyTests(unittest.TestCase):
    def test_the_module_has_no_way_to_remove_anything(self) -> None:
        source = Path(cleanup.__file__).read_text(encoding="utf-8")
        for word in ("remove(", "rmtree", "unlink", "rename", "replace(src", '"w"', "shutil", "write_text"):
            self.assertNotIn(word, source)


if __name__ == "__main__":
    unittest.main()
