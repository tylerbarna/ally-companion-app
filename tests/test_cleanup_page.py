"""The games list as a help for making room: its route, its order and filters, and the backup before a game is moved."""

from __future__ import annotations

import json
import os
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

from ally_companion.features.save_picker import load_scan, store_scan
from ally_companion.safety import SafetyViolationError
from ally_companion.web import server
from ally_companion.web.server import create_server
from ally_companion.web.ui import render_console_html

DAY = 86400
GAMES = [
    {"store": "steam", "id": "1", "name": "Oak", "drive": "C", "size_bytes": 5 * 1024**3},
    {"store": "xbox", "id": "Birch", "name": "Birch", "drive": "C", "size_bytes": 0},
]


class RouteTests(unittest.TestCase):
    def start(self, *, demo: bool) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(Path(tmp.name) / "settings")})
        env.start()
        self.addCleanup(env.stop)
        self.server, self.state = create_server(port=0, demo=demo)
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.state.cleanup)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        if not demo:
            self.state.config.host = "192.0.2.7"
            self.state._cached_overview = {"all_games": GAMES, "environment": {"steam_path": "C:\\Steam"}}

    def ask(self, path: str, body: dict[str, Any] | None = None, token: str | None = None) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.state.port}{path}", data=None if body is None else json.dumps(body).encode(),
            headers={"X-Ally-Token": token or self.state.token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def facts(self, steam: Any, backups: Any, played: Any = None) -> dict[str, Any]:
        with (
            mock.patch.object(server, "read_playtime", **(played or {"return_value": {"sessions": [], "tracked": []}})) as counted,
            mock.patch.object(server, "read_steam_times", **steam) as asked,
            mock.patch.object(server, "list_save_snapshots", **backups),
        ):
            code, out = self.ask("/api/storage/facts")
        self.assertEqual((code, out["ok"], set(out["games"])), (200, True, {"steam:1:C", "xbox:Birch:C"}))
        self.assertEqual(asked.call_args.kwargs, {"steam_path": "C:\\Steam", "games": GAMES})
        self.assertIsNotNone(counted.call_args_list[0].args[0], "the handheld itself is asked, not only the copy here")
        return out

    def test_a_part_that_fails_is_named_and_the_rest_still_counts(self) -> None:
        self.start(demo=False)
        now = int(time.time())
        cfg = self.state.config_snapshot()
        saves = {"name": "Oak", "modified": now - 9 * DAY, "cloud": {"state": "none", "detail": "Not online."}}
        store_scan(cfg, {"scanned_at": now, "games": [saves]}, [])
        steam = {"return_value": {"accounts": [{"1": [now - 9 * DAY, 60]}], "manifests": {}, "unreadable": 0}}
        backups = {"return_value": {"ok": True, "last_backups": {"Oak": {"at": now - DAY, "single_saves": False}}}}
        played = {"id": "a", "source": "tracker", "game": "Birch", "store": "xbox", "store_id": "", "start": now - 999, "end": now - 99, "seconds": 900}
        lost = {"side_effect": SafetyViolationError("The handheld is away.")}

        oak = self.facts(steam, backups)["games"]["steam:1:C"]
        self.assertEqual((oak["last_played"], oak["play_seconds"], oak["save_state"], oak["save_name"]), (now - 9 * DAY, 3600, "backed_up", "Oak"))
        fetched = {"sessions": [played], "tracked": [[now - 2000, now]]}
        birch = self.facts(steam, backups, {"return_value": fetched})["games"]["xbox:Birch:C"]
        self.assertEqual((birch["last_played"], birch["play_seconds"], birch["play_seconds_from"]), (now - 99, 900, "tracker"))
        old_copy = {"sessions": [played], "tracked": [[now - 2000, now - 90 * 60]]}

        def away(transport: Any, **_: Any) -> dict[str, Any]:
            if transport is not None:
                raise SafetyViolationError("The handheld is away.")
            return old_copy

        birch = self.facts(steam, backups, {"side_effect": away})["games"]["xbox:Birch:C"]
        self.assertEqual((birch["last_played"], birch["play_seconds"]), (None, 900))  # it may have been played since
        out = self.facts(lost, backups)
        self.assertEqual((out["notes"], out["games"]["steam:1:C"]["last_played"]), (["The handheld is away."], None))
        self.assertEqual(out["games"]["steam:1:C"]["save_state"], "backed_up")
        for broken in (lost, {"return_value": {"ok": False, "error": "No answer."}}):
            oak = self.facts(steam, broken)["games"]["steam:1:C"]
            self.assertEqual((oak["play_seconds"], oak["save_state"]), (3600, "unknown"))

    def test_only_this_page_may_ask(self) -> None:
        self.start(demo=False)
        with mock.patch.object(server, "read_steam_times") as asked:
            self.assertIn(self.ask("/api/storage/facts", token="wrong")[0], (401, 403))
        asked.assert_not_called()

    def test_preview_mode_asks_no_handheld(self) -> None:
        self.start(demo=True)
        with mock.patch.object(server, "read_steam_times") as asked:
            code, out = self.ask("/api/storage/facts")
        asked.assert_not_called()
        states = {key.split(":")[0]: (row["save_state"], row["last_played"] is None) for key, row in out["games"].items()}
        self.assertEqual((code, states["xbox"]), (200, ("unknown", False)))  # only Playtime knows when this one was played
        self.assertEqual({row["save_state"] for row in out["games"].values()}, {"cloud", "neither", "unknown"})

    def test_a_backup_from_the_games_list_does_not_change_the_choice_on_the_saves_page(self) -> None:
        self.start(demo=False)
        cfg = self.state.config_snapshot()
        scan = {"scanned_at": 1, "games": [{"name": "Oak"}, {"name": "Birch"}, {"name": "Elm"}]}
        for body, skipped in (({"remember": False}, ["Elm"]), ({}, ["Birch", "Elm"])):
            store_scan(cfg, scan, ["Elm"])
            with mock.patch.object(server, "back_up_chosen", return_value={"ok": True}) as made:
                job = self.ask("/api/saves/backup-chosen", {"games": ["Oak"], **body})[1]["job"]
                end = time.monotonic() + 20
                while self.state.job_manager.get(job["job_id"]).status in ("queued", "running"):  # type: ignore[union-attr]
                    self.assertLess(time.monotonic(), end)
                    time.sleep(0.02)
            self.assertEqual(made.call_args.kwargs["games"], ["Oak"])
            self.assertEqual(load_scan(cfg)["skip"], skipped)


@unittest.skipUnless(shutil.which("node"), "needs Node")
class ListTests(unittest.TestCase):
    """Runs the page's own code for the list, with stand-ins for the parts of the page."""

    def run_page(self, steps: str) -> Any:
        page = render_console_html("token")

        def cut(start: str, end: str = "\n}\n") -> str:
            at = page.index(start)
            return page[at:page.index(end, at) + len(end)]

        names = ("esc", "fmtGib", "fmtDay", "byGameName", "nothingReadYet", "getSelectedDestDrive", "computeDeviceCacheKey", "fmtPlay", "renderGamesTable",
                 "saveQuestion")
        js = """
const parts = {};
const document = {
  getElementById: (id) => parts[id] || (parts[id] = {value: "", textContent: "", innerHTML: "", hidden: false}),
  querySelectorAll: () => [],
};
let stateCache = null; const showCovers = () => {}; const coverBox = () => "";
""" + cut("const STORE_NAMES", "\n") + cut("const GAME_FACTS_MAX_AGE", "function renderGamesTable")[:-len("function renderGamesTable")]
        js += "\n".join(cut(f"function {name}(") for name in names)
        js += """
const now = Date.now() / 1000, day = 86400;
const game = (name, store, drive, gib) => ({name, store, id: name, drive, size_bytes: gib * 1024 ** 3, can_move_to_sd: true});
const ready = (facts) => {
  stateCache = {connection: {ok: true}, environment: {volumes: [{letter: "C"}, {letter: "D"}]}, all_games: [
    game("Oak", "steam", "C", 5), game("Birch", "xbox", "C", 0), game("Elm", "steam", "D", 80), game("Yew", "steam", "C", 2)]};
  gameFacts = facts;
};
const known = {
  "steam:Oak:C": {last_played: now - 200 * day, play_seconds: 0, save_state: "neither", save_name: "Oak!"},
  "steam:Elm:D": {last_played: now - day, play_seconds: 7200, save_state: "cloud", save_name: "Elm"},
  "steam:Yew:C": {last_played: now - 40 * day, play_seconds: null, save_state: "unknown", save_name: ""},
};
const shown = () => { renderGamesTable(); return [...parts.gamesBody.innerHTML.matchAll(/data-info-name="([^"]+)"/g)].map((m) => m[1]).join(" "); };
""" + steps
        done = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=60, check=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(done.stdout)

    def test_unknown_comes_last_in_both_directions(self) -> None:
        got = self.run_page("""ready(known); const out = {};
for (const by of ["name", "store", "drive", "size", "last", "time", "saves"]) out[by] = [false, true].map((down) => { gameSort = {by, down}; return shown(); });
console.log(JSON.stringify(out));""")
        self.assertEqual(got, {
            "name": ["Birch Elm Oak Yew", "Yew Oak Elm Birch"],
            "store": ["Elm Oak Yew Birch", "Birch Elm Oak Yew"],
            "drive": ["Birch Oak Yew Elm", "Elm Birch Oak Yew"],
            "size": ["Yew Oak Elm Birch", "Elm Oak Yew Birch"],
            "last": ["Oak Yew Elm Birch", "Elm Yew Oak Birch"],
            "time": ["Oak Elm Birch Yew", "Elm Oak Birch Yew"],
            "saves": ["Elm Oak Birch Yew", "Oak Elm Birch Yew"],
        })

    def test_a_game_with_an_unknown_date_is_never_called_unplayed(self) -> None:
        got = self.run_page("""ready(known); const out = {};
for (const months of ["", "1", "3", "12"]) { document.getElementById("gameIdleFilter").value = months; out[months] = [shown(), parts.gameFactsNote.textContent]; }
parts.gameIdleFilter.value = ""; parts.gameSavesFilter = {value: "unknown"}; out.unknown = [shown()];
parts.gameSavesFilter.value = ""; parts.gameStoreFilter = {value: "steam"}; out.steam = [shown()];
console.log(JSON.stringify(out));""")
        note = "1 game is not shown because it is unknown when it was last played."
        self.assertEqual(got, {"": ["Birch Elm Oak Yew", ""], "1": ["Oak Yew", note], "3": ["Oak", note], "12": ["", note],
                               "unknown": ["Birch Yew"], "steam": ["Elm Oak Yew"]})

    def test_the_list_is_asked_again_after_the_backups_or_saves_changed(self) -> None:
        page = render_console_html("token")
        for start in ("async function loadSnapshots(", "async function findMySaves("):
            at = page.index(start)
            self.assertIn("gameFactsAt = 0;", page[at:page.index("\n}\n", at)], start)
        at = page.index("async function deleteBackup(")
        self.assertIn("await loadSnapshots();", page[at:page.index("\n}\n", at)])

    def test_an_empty_list_says_why(self) -> None:
        got = self.run_page("""const said = () => { shown(); return parts.gamesBody.innerHTML.replace(/<[^>]+>/g, ""); }; const out = [];
ready(null); out.push(said().includes("Reading..."));
stateCache.connection.ok = false; stateCache.is_offline_cache = true; out.push(said().includes("Reading..."));
stateCache.all_games = []; stateCache.connection.ok = true; out.push(said());
stateCache = {connection: {ok: false}, all_games: []}; out.push(said());
ready(known); parts.gameSearchInput.value = "zzz"; out.push(said());
console.log(JSON.stringify(out));""")
        self.assertEqual(got, [True, False, "No games were found. If some are installed, choose Refresh.",
                               "Your games show here once the handheld is connected.", "No matching games found."])

    def test_the_chosen_games_and_what_they_free(self) -> None:
        got = self.run_page("""ready(known); const text = () => parts.gamePickText.innerHTML.replace(/<[^>]+>/g, " ").replace(/\\s+/g, " ").trim(); const out = [];
shown(); out.push(parts.gamePickBar.hidden);
stateCache.all_games.forEach((g) => gamePick.add(gameKey(g))); shown(); out.push(text(), parts.backUpPickedBtn.hidden);
gamePick.clear(); gamePick.add("steam:Elm:D"); shown(); out.push(text(), parts.backUpPickedBtn.hidden);
stateCache.all_games = stateCache.all_games.filter((g) => g.name !== "Elm"); shown(); out.push(gamePick.size, parts.gamePickBar.hidden);
console.log(JSON.stringify(out));""")
        self.assertTrue(got[0])
        self.assertIn("4 games chosen. Uninstalling them frees 7.00 GiB on drive C and 80.00 GiB on drive D. The size of 1 game is unknown.", got[1])
        self.assertIn("Check the saves of Oak, Birch and Yew first.", got[1])
        self.assertIn("Installed apps", got[1])
        self.assertFalse(got[2])
        self.assertIn("1 game chosen. Uninstalling it frees 80.00 GiB on drive D. For a Steam game", got[3])
        self.assertEqual(got[4:], [True, 0, True])

    def test_the_question_before_a_move_offers_a_backup_only_when_it_helps(self) -> None:
        got = self.run_page("""ready(known); console.log(JSON.stringify(["Oak", "Elm", "Yew", "Birch"].map((id) => saveQuestion(id).name)));""")
        self.assertEqual(got, ["Oak!", "", "", ""])

    def test_the_backup_comes_before_the_move_and_a_failed_one_stops_it(self) -> None:
        page = render_console_html("token")
        js = ""
        for name in ("backUpSavesOf", "afterSaveBackup"):
            at = page.index(f"async function {name}(")
            js += page[at:page.index("\n}\n", at) + 3]
        steps = """
const boxes = {confirmExtraChk: {checked: true}, backUpPickedBtn: {}}; const document = {getElementById: (id) => boxes[id]};
let activeJobId, answer, seen = []; const updateJobBanner = () => {}, showResult = () => {}, loadGameFacts = () => {}, listedGames = () => [], sentenceList = String;
const canBackUp = () => false, factsOf = () => ({}), showBanner = (m) => seen.push(m), showError = (e) => seen.push(e.message);
const api = async (path, o) => { seen.push([path, o.body]); return {job: {job_id: "j"}}; }; const followJob = async () => answer;
""" + js + """
(async () => {
  const out = [];
  for (const [ticked, name, end] of [[true, "Oak", {status: "completed", result: {ok: true}}], [true, "Oak", {status: "completed", result: {ok: false, error: "Full."}}],
      [true, "Oak", {status: "cancelled"}], [false, "Oak", null], [true, "", null]]) {
    seen = []; answer = end; boxes.confirmExtraChk.checked = ticked;
    await afterSaveBackup(name, async () => { seen.push("moved"); }); await new Promise((r) => setTimeout(r, 20)); out.push(seen);
  }
  console.log(JSON.stringify(out));
})();"""
        done = subprocess.run(["node", "-"], input=steps, capture_output=True, encoding="utf-8", timeout=60, check=False)
        asked = ["/api/saves/backup-chosen", {"games": ["Oak"], "remember": False}]
        self.assertEqual(json.loads(done.stdout or "null"), [
            [asked, "moved"], [asked, "Full. The game was not touched."], [asked, "The backup was stopped. The game was not touched."], ["moved"], ["moved"],
        ], done.stderr)


if __name__ == "__main__":
    unittest.main()
