"""Covers in the game lists, made from pictures the handheld already has."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Thread
from typing import Any
from unittest import mock
from urllib.request import Request, urlopen

from ally_companion.features import covers
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from ally_companion.web import ui
from ally_companion.web.demo_data import demo_capture_png
from ally_companion.web.server import create_server


class _Here:
    """Runs the handheld's script on this computer. ``shrink`` replaces the Windows picture code where there is none."""

    def __init__(self, shrink: str = "def _small_jpeg(raw, w):\n    return raw if raw.startswith(b'pic') else None\n") -> None:
        self.asked: list[list[str]] = []
        self.shrink = shrink
        self.fail: Exception | None = None

    def run_python(self, code: str, timeout: int = 60) -> CommandResult:
        if self.fail:
            raise self.fail
        self.asked.append([g[0] for g in json.loads(next(ln for ln in code.splitlines() if ln.startswith("games = "))[8:])])
        code = code.replace("from concurrent.futures", f"{self.shrink}\nfrom concurrent.futures", 1)
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=timeout, check=False)
        return CommandResult(done.returncode, done.stdout, done.stderr)


class CoverTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cache = self.root / "Steam" / "appcache" / "librarycache"
        self.keep = self.root / "keep"

    def _file(self, path: Path, data: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def _covers(self, handheld: Any, games: list[dict[str, Any]]) -> dict[str, Any]:
        got = covers.game_covers(handheld, games, str(self.root / "Steam"), self.keep)
        return {"complete": got["complete"], **{k: base64.b64decode(v) for k, v in got["covers"].items()}}

    def test_steam_pictures_in_every_place_steam_keeps_them(self) -> None:
        self._file(self.cache / "10" / "header.jpg", b"pic old place")
        self._file(self.cache / "20" / "aaaa" / "library_header.jpg", b"pic new place")
        self._file(self.cache / "30_header.jpg", b"pic oldest place")
        old = self._file(self.cache / "40" / "aaaa" / "header.jpg", b"pic before")
        self._file(self.cache / "40" / "bbbb" / "header.jpg", b"pic after")
        os.utime(old, (1, 1))
        self._file(self.cache / "50" / "header.jpg", b"broken")
        self._file(self.cache / "50" / "library_600x900.jpg", b"pic instead of the broken one")
        games = [{"store": "steam", "id": str(n)} for n in (10, 20, 30, 40, 50, 60)] + [{"store": "steam_archived", "id": "10"}]
        self.assertEqual(self._covers(_Here(), games), {
            "complete": True, "steam:10": b"pic old place", "steam:20": b"pic new place", "steam:30": b"pic oldest place",
            "steam:40": b"pic after", "steam:50": b"pic instead of the broken one",
        })

    def test_xbox_uses_the_logo_its_settings_file_names_and_stays_in_the_game_folder(self) -> None:
        self._file(self.root / "secret.png", b"pic outside the game")
        for name, square, logo in (("Good", r"Art\Big.png", "x.png"), ("Escape", r"..\..\secret.png", "Logo.png")):
            content = self.root / "XboxGames" / name / "Content"
            self._file(content / "MicrosoftGame.config", f'\ufeff<ShellVisuals Square150x150Logo="{square}" StoreLogo="{logo}"/>'.encode())
            self._file(content / "Art" / "Big.png", b"pic big")
            self._file(content / "Logo.png", b"pic store logo")
        games = [{"store": "xbox", "id": n, "install_dir": str(self.root / "XboxGames" / n)} for n in ("Good", "Escape", "Gone")]
        games.append({"store": "epic", "id": "Other", "install_dir": str(self.root)})
        self.assertEqual(self._covers(_Here(), games), {"complete": True, "xbox:Good": b"pic big", "xbox:Escape": b"pic store logo"})

    def test_the_handheld_is_asked_only_about_new_games(self) -> None:
        self._file(self.cache / "10" / "header.jpg", b"pic")
        handheld, ten, twenty = _Here(), {"store": "steam", "id": "10"}, {"store": "steam", "id": "20"}
        self._covers(handheld, [ten])
        self._covers(handheld, [ten, twenty])
        self._covers(handheld, [ten, twenty])
        self.assertEqual(handheld.asked, [["steam:10"], ["steam:20"]])
        with mock.patch.object(time, "time", return_value=time.time() + covers.TRY_AGAIN_SECONDS + 60):
            self._covers(handheld, [ten, twenty])
        self.assertEqual(handheld.asked[2:], [["steam:20"]])  # Steam may have fetched one since

    def test_a_sleeping_handheld_leaves_the_kept_pictures(self) -> None:
        self._file(self.cache / "10" / "header.jpg", b"pic")
        handheld, games = _Here(), [{"store": "steam", "id": "10"}, {"store": "steam", "id": "20"}]
        self._covers(handheld, games[:1])
        for fail in (SafetyViolationError("asleep"), OSError("gone")):
            handheld.fail = fail
            self.assertEqual(self._covers(handheld, games), {"complete": False, "steam:10": b"pic"})
        handheld.fail = None
        self.assertTrue(self._covers(handheld, games)["complete"])
        (self.keep / covers.COVERS_FILE).write_text("[broken", encoding="utf-8")
        self.assertEqual(self._covers(handheld, games)["steam:10"], b"pic")

    def test_emulated_games_use_the_pictures_es_de_downloaded(self) -> None:
        rom_root, home = self.root / "Emulation", self.root / "home"
        media = rom_root / "storage" / "downloaded_media"
        self._file(media / "gba" / "covers" / "Dr. Game (USA).jpg", b"pic cover")
        self._file(media / "gba" / "screenshots" / "Dr. Game (USA).png", b"pic screenshot")
        self._file(media / "gba" / "screenshots" / "No Cover.png", b"pic only this")
        self._file(media / "psx" / "covers" / "Rally" / "Disc.png", b"pic in a folder of its own")
        chosen = self._file(self.root / "Chosen" / "snes" / "covers" / "Far.png", b"pic in the chosen folder")
        self._file(home / "ES-DE" / "settings" / "es_settings.xml",
                   f'<string name="MediaDirectory" value="{chosen.parents[2]}" />'.encode())
        names = ["gba/Dr. Game (USA).gba", "gba/No Cover.gba", "psx/Rally/Disc.cue", "snes/Far.sfc", "snes/None.sfc"]
        handheld = _Here()

        def ask(games: list[str]) -> dict[str, Any]:
            with mock.patch.dict(os.environ, {"USERPROFILE": str(home), "APPDATA": ""}):
                got = covers.rom_covers(handheld, games, str(rom_root), self.keep)
            return {"complete": got["complete"], **{k: base64.b64decode(v) for k, v in got["covers"].items()}}

        expected = {
            "complete": True, "rom:gba/Dr. Game (USA).gba": b"pic cover", "rom:gba/No Cover.gba": b"pic only this",
            "rom:psx/Rally/Disc.cue": b"pic in a folder of its own", "rom:snes/Far.sfc": b"pic in the chosen folder",
        }
        self.assertEqual(ask(names), expected)
        self.assertEqual(ask(names), expected)
        self.assertEqual(len(handheld.asked), 1)
        handheld.fail = SafetyViolationError("asleep")
        self.assertEqual(ask([names[0], "gba/New.gba"]), {"complete": False, "rom:gba/Dr. Game (USA).gba": b"pic cover"})
        handheld.fail = None
        self._file(media / "snes" / "covers" / "None.png", b"pic downloaded a minute later")
        later = time.time() + 60
        with mock.patch.object(covers.time, "time", return_value=later):
            self.assertEqual(ask(["snes/None.sfc"]), {"complete": True, "rom:snes/None.sfc": b"pic downloaded a minute later"})
        for bad in ("../x.gba", "gba/../../x.gba", "gba/", "gba", r"gba/..\x.gba", "C:/x.gba", "gba//x.gba"):
            with self.assertRaises(SafetyViolationError, msg=bad):
                ask([bad])

    @unittest.skipUnless(os.name == "nt", "Windows makes the pictures small")
    def test_windows_makes_a_small_jpeg(self) -> None:
        self._file(self.cache / "10" / "header.jpg", demo_capture_png("med_0123456789abcdef0123"))
        got = self._covers(_Here(shrink=""), [{"store": "steam", "id": "10"}])["steam:10"]
        self.assertTrue(got.startswith(b"\xff\xd8\xff") and len(got) < 20000, len(got))


class CoverPageTests(unittest.TestCase):
    def test_the_page_gets_covers_for_the_games_it_shows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            server, state = create_server(port=0, transport_override=mock.Mock())
            Thread(target=server.serve_forever, daemon=True).start()
            state._cached_overview = {"all_games": [{"store": "steam", "id": "10"}], "environment": {"steam_path": "S"}}
            try:
                with mock.patch("ally_companion.web.server.game_covers", return_value={"covers": {}, "complete": True}) as asked:
                    req = Request(f"http://127.0.0.1:{state.port}/api/covers", headers={"X-Ally-Token": state.token})
                    with urlopen(req, timeout=20) as resp:
                        self.assertEqual(json.loads(resp.read()), {"covers": {}, "complete": True})
                self.assertEqual(asked.call_args.args[1:], ([{"store": "steam", "id": "10"}], "S", Path(tmp) / "covers"))
            finally:
                server.shutdown()
                server.server_close()

    def test_the_page_gets_covers_for_the_emulated_games_it_lists(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            server, state = create_server(port=0, transport_override=mock.Mock())
            Thread(target=server.serve_forever, daemon=True).start()

            def get(path: str) -> Any:
                req = Request(f"http://127.0.0.1:{state.port}{path}", headers={"X-Ally-Token": state.token})
                with urlopen(req, timeout=20) as resp:
                    return json.loads(resp.read())

            ask = "/api/emulation/covers?game=gba%2FA%20%2B%20B.gba&game=snes%2FC.sfc"
            try:
                self.assertEqual(get(ask), {"covers": {}, "complete": False})
                with mock.patch("ally_companion.web.server.list_rom_library", return_value={"ok": True, "root": "D:\\Emulation", "games": []}):
                    get("/api/emulation/library")
                with mock.patch("ally_companion.web.server.rom_covers", return_value={"covers": {}, "complete": True}) as asked:
                    self.assertTrue(get(ask)["complete"])
                self.assertEqual(asked.call_args.args[1:], (["gba/A + B.gba", "snes/C.sfc"], "D:\\Emulation", Path(tmp) / "covers"))
            finally:
                server.shutdown()
                server.server_close()

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_covers_of_emulated_games_are_asked_for_a_screenful_at_a_time(self) -> None:
        html = ui.render_console_html("t")
        js = html[html.index("const covers = new Map();"):html.index("async function loadCovers()")] + """
const boxes = Array.from({length: 90}, (_, n) => ({dataset: {cover: `rom:gba/${n} & more.gba`}, firstElementChild: {}}));
globalThis.document = {querySelectorAll: () => boxes};
let emuLibrary = {}, asked = [], answer = {covers: {}, complete: true};
async function api(path) { asked.push(new URL("http://x" + path).searchParams.getAll("game")); return answer; }
(async () => {
  await Promise.all([loadRomCovers(), loadRomCovers()]);
  await loadRomCovers();
  const out = [asked.map((g) => g.length), asked[2][9]];
  coversAsked.clear(); asked = []; answer = {covers: {}, complete: false};
  await loadRomCovers();
  out.push(asked.length, coversAsked.size);
  console.log(JSON.stringify(out));
})();"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [[40, 40, 10], "gba/89 & more.gba", 1, 0], out.stderr)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_the_restore_dialog_shows_covers_and_plain_names(self) -> None:
        html = ui.render_console_html("t")
        cut = lambda start, end: html[html.index(start):html.index(end, html.index(start))]
        js = """
const esc = (s) => String(s).replace(/[&<>"]/g, "?");
const nodes = {};
globalThis.document = {getElementById: (id) => nodes[id] ||= {value: ""}, querySelectorAll: () => []};
const stateCache = {all_games: [{store: "steam", id: "10", name: "Ten™"}]};
""" + cut("const covers = new Map();", "async function loadCovers()") + cut("function renderRestore()", 'document.getElementById("restoreSearchInput").addEventListener') + """
const file = {files: 1, places: ["C:/x"]};
restoreInfo = {games: new Map([["Ten", file], ["EmuDeck Saves (D:/Emulation)", file], ["EmuDeck Saves", file]]), picked: new Set(), busy: false};
renderRestore();
const all = nodes.restoreList.innerHTML;
nodes.restoreSearchInput.value = "emulator";
renderRestore();
console.log(JSON.stringify([all, nodes.restoreList.innerHTML]));"""
        out = subprocess.run(["node", "-"], input="let restoreInfo;" + js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertTrue(out.stdout, out.stderr)
        rows, found = json.loads(out.stdout)
        self.assertIn('data-cover="steam:10" aria-hidden="true">T</span>', rows)
        self.assertEqual(rows.count('class="cover"'), 3)
        self.assertIn('data-restore-game="EmuDeck Saves"', rows)  # the handheld still gets its own name
        self.assertIn('<span class="save-name">Emulator saves (D:/Emulation)</span>', rows)
        self.assertEqual(found.count("data-restore-game"), 2)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_letters_first_then_pictures_and_one_request(self) -> None:
        html = ui.render_console_html("t")
        js = html[html.index("const covers = new Map();"):html.index("function renderGamesTable()")] + """
const esc = (s) => String(s).replace(/[&<>"]/g, "?");
const computeDeviceCacheKey = (d) => d.device;
const box = (key) => ({dataset: {cover: key}, firstElementChild: null, replaceChildren(i) { this.firstElementChild = i; }});
const boxes = [box("steam:10"), box("epic:X")];
globalThis.document = {querySelectorAll: () => boxes, createElement: () => ({})};
let stateCache = {device: "a", all_games: [{store: "steam_archived", id: "10", name: "Ten"}, {store: "epic", id: "X", name: "X"}]};
let asked = 0, answer = {covers: {}, complete: false}, during = () => {};
async function api() { asked += 1; during(); return answer; }
(async () => {
  const out = [coverBox({store: "steam", id: "1", name: "“ébène”"}), coverBox({name: "???"}), gameByName("TEN!").id, gameByName("Other").name];
  await loadCovers(); await loadCovers();
  out.push(asked);
  answer = {covers: {"steam:10": "AAAA"}, complete: true};
  await Promise.all([loadCovers(), loadCovers()]); await loadCovers();
  out.push(asked, boxes[0].firstElementChild.src, boxes[1].firstElementChild);
  stateCache.all_games.push({store: "steam", id: "20"});
  answer = {covers: {"steam:20": "BBBB"}, complete: true};
  during = () => { if (stateCache.device === "b") answer = {covers: {"steam:30": "CCCC"}, complete: true}; stateCache = {device: "b", all_games: [{store: "steam", id: "30"}]}; };
  await loadCovers();
  await new Promise((r) => setTimeout(r, 20));
  out.push(covers.has("steam:20"), covers.has("steam:30"), asked);
  console.log(JSON.stringify(out));
})();"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [
            '<span class="cover" data-cover="steam:1" aria-hidden="true">É</span>',
            '<span class="cover" data-cover=":" aria-hidden="true"></span>',
            "10", "Other", 2, 3, "data:image/jpeg;base64,AAAA", None, False, True, 5,
        ], out.stderr)
