"""Game info: off until turned on, sends only a name or number, and never shows another game's facts."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from threading import Thread
from typing import Any
from unittest import mock

from ally_companion.config import CompanionConfig, load_config
from ally_companion.features import game_info
from ally_companion.safety import SafetyViolationError
from ally_companion.sync import NEVER_SYNCED_CONFIG_FIELDS
from ally_companion.web import ui
from ally_companion.web.server import create_server

_JPEG = b"\xff\xd8\xff" + b"x" * 20
_PICTURE = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/1/header.jpg"


def _app(name: str, kind: str = "game", **more: Any) -> dict[str, Any]:
    return {
        "type": kind, "name": name, "short_description": "Farm &amp; <b>fish</b>.", "header_image": _PICTURE,
        "release_date": {"coming_soon": False, "date": "Feb 26, 2016"}, "developers": ["ConcernedApe"],
        "genres": [{"id": "23", "description": "Indie"}], "categories": [{"id": 2, "description": "Single-player"}], **more,
    }


def _page(title: str, about: str, start: str = "") -> dict[str, Any]:
    return {"title": title, "description": about, "extract": start or f"{title} is a video game."}


class _Sites:
    """Stands in for both sites, and records what was sent to them."""

    def __init__(self) -> None:
        self.apps: dict[str, dict[str, Any]] = {}
        self.search: list[dict[str, Any]] = []
        self.pages: list[dict[str, Any]] = []
        self.asked: list[str] = []
        self.fail: BaseException | None = None

    def read(self, url: str, **_kw: Any) -> bytes:
        self.asked.append(url)
        if self.fail:
            raise self.fail
        parts = urllib.parse.urlsplit(url)
        if parts.path.endswith(".jpg"):
            return _JPEG
        if parts.path == "/api/appdetails":
            app_id = urllib.parse.parse_qs(parts.query)["appids"][0]
            data = self.apps.get(app_id)
            return json.dumps({app_id: {"success": True, "data": data} if data else {"success": False}}).encode()
        if parts.path == "/api/storesearch/":
            return json.dumps({"total": len(self.search), "items": self.search}).encode()
        return json.dumps({"query": {"pages": self.pages}} if self.pages else {"batchcomplete": True}).encode()


class LookUpTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.kept = Path(tmp.name) / "game-info"
        self.sites = _Sites()
        patcher = mock.patch.object(game_info, "_read", side_effect=self.sites.read)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _find(self, name: str, *, store: str = "", game_id: str = "", system: str = "") -> Any:
        return game_info.look_up_game({"name": name, "store": store, "id": game_id, "system": system}, self.kept)

    def test_a_steam_game_is_found_by_number_and_kept(self) -> None:
        self.sites.apps["413150"] = _app("Stardew Valley")
        info = self._find("Stardew Valley", store="steam", game_id="413150")
        self.assertEqual((info["name"], info["summary"], info["source"]), ("Stardew Valley", "Farm & fish .", "Steam"))
        self.assertTrue(info["image"].startswith("data:image/jpeg;base64,"))
        self.assertEqual([f["label"] for f in info["facts"]], ["Released", "Made by", "Type", "Players"])
        self.assertNotIn("Stardew", "".join(self.sites.asked))  # the number is enough
        before = len(self.sites.asked)
        self.assertEqual(self._find("Stardew Valley", store="steam", game_id="413150"), info)
        self.assertEqual(len(self.sites.asked), before)
        game_info.forget_game_info(self.kept)
        self.assertFalse(self.kept.exists())

    def test_other_stores_match_by_name_without_the_edition(self) -> None:
        self.sites.search = [
            {"type": "app", "id": 2, "name": "Hollow Knight: Silksong"}, {"type": "app", "id": 3, "name": "Hollow Knight"},
            {"type": "app", "id": 1, "name": "Hollow Knight™"},
        ]
        self.sites.apps = {"3": _app("Hollow Knight", "music"), "1": _app("Hollow Knight")}
        info = self._find("Hollow Knight: Voidheart Edition", store="xbox", game_id="x")
        self.assertEqual(info["url"], "https://store.steampowered.com/app/1/")
        self.sites.search = self.sites.search[:1]
        self.assertIsNone(self._find("Hollow Knight", store="xbox"))

    def test_an_old_console_never_gets_a_newer_game_with_the_same_name(self) -> None:
        self.sites.pages = [
            _page("Doom (franchise)", "American media franchise"), _page("Doom (2016 video game)", "First-person shooter"),
            _page("Doom (1993 video game)", "First-person shooter game"), _page("Doom II", "1994 video game"),
        ]
        info = self._find("Doom", system="snes")
        self.assertEqual((info["name"], info["source"]), ("Doom (1993 video game)", "Wikipedia"))
        self.assertEqual(info["facts"], [{"label": "Released", "value": "1993"}])
        self.assertIsNone(self._find("Doom", store="epic"))  # either could be meant
        self.assertFalse(any("steam" in url for url in self.sites.asked[:1]))

    def test_names_from_game_files_match(self) -> None:
        for name, title in (
            ("Legend of Zelda, The - A Link to the Past", "The Legend of Zelda: A Link to the Past"),
            ("Pokemon - Emerald Version", "Pokémon Emerald"), ("Banjo Kazooie", "Banjo-Kazooie"),
            ("Yoshis Island", "Yoshi's Island"), ("Command & Conquer", "Command and Conquer"),
        ):
            with self.subTest(name=name):
                self.sites.pages = [_page(title + " 2", "2001 video game"), _page(title, "1999 video game")]
                self.assertEqual(self._find(name, system="gba")["name"], title)
        self.sites.pages = [_page("Sonic the Hedgehog", "Video game and media franchise"), _page("Tron", "1982 film")]
        self.assertIsNone(self._find("Sonic the Hedgehog", system="genesis"))
        self.assertIsNone(self._find("Tron", system="atari2600"))

    def test_problems_are_explained(self) -> None:
        busy = urllib.error.HTTPError("https://en.wikipedia.org/", 429, "Too Many Requests", {}, io.BytesIO())  # type: ignore[arg-type]
        for problem, words in (
            (busy, "Wikipedia is getting too many requests"), (urllib.error.URLError("no route"), "Could not reach Wikipedia"),
            (json.JSONDecodeError("x", "y", 0), "Wikipedia sent an answer"),
        ):
            self.sites.fail = problem
            with self.subTest(words=words), self.assertRaisesRegex(SafetyViolationError, words):
                self._find("Tetris", system="gb")
        for bad in ("", "a\nb", "x" * 201):
            with self.assertRaises(SafetyViolationError):
                self._find(bad)
        self.assertFalse(self.kept.exists())

    def test_a_missing_picture_does_not_lose_the_facts(self) -> None:
        self.sites.apps["5"] = _app("Game", header_image="https://example.com/a.jpg")
        with mock.patch.object(game_info, "_image", return_value=""):
            self.assertEqual(self._find("Game", store="steam", game_id="5")["image"], "")


class SitesTests(unittest.TestCase):
    def test_only_the_named_sites_are_contacted(self) -> None:
        for url in ("http://store.steampowered.com/a", "https://example.com/a.jpg", "https://evilsteamstatic.com/a",
                    "https://store.steampowered.com.example.com/", "file:///etc/hosts", ""):
            with self.subTest(url=url), self.assertRaises(ValueError):
                game_info._read(url)
        with self.assertRaises(ValueError):
            game_info._SameSites().redirect_request(
                urllib.request.Request(_PICTURE), None, 302, "Found", {}, "https://example.com/")
        with mock.patch.object(game_info, "_read", return_value=b"<html>not a picture</html>"):
            self.assertEqual(game_info._image(_PICTURE), "")


class SwitchTests(unittest.TestCase):
    def _serve(self, *, demo: bool) -> Any:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        server, state = create_server(
            port=0, demo=demo, cfg=CompanionConfig(), transport_override=None if demo else mock.Mock())
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return state

    def _post(self, state: Any, path: str, body: dict[str, Any]) -> dict[str, Any]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{state.port}{path}", data=json.dumps(body).encode(),
            headers={"X-Ally-Token": state.token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read())

    def test_nothing_is_sent_until_it_is_turned_on(self) -> None:
        state = self._serve(demo=False)
        sites = _Sites()
        sites.apps["413150"] = _app("Stardew Valley")
        game = {"name": "Stardew Valley", "store": "steam", "id": "413150"}
        with mock.patch.object(game_info, "_read", side_effect=sites.read):
            self.assertEqual(self._post(state, "/api/game-info", game), {"ok": True, "enabled": False, "info": None})
            self.assertEqual(sites.asked, [])
            self.assertTrue(self._post(state, "/api/game-info/switch", {"on": True})["enabled"])
            self.assertTrue(load_config().game_info_enabled)
            self.assertEqual(self._post(state, "/api/game-info", game)["info"]["name"], "Stardew Valley")
            self.assertEqual(len(list(state.game_info_dir().iterdir())), 1)
            self.assertFalse(self._post(state, "/api/game-info/switch", {"on": False})["enabled"])
        self.assertFalse(load_config().game_info_enabled)
        self.assertFalse(state.game_info_dir().exists())
        self.assertIn("game_info_enabled", NEVER_SYNCED_CONFIG_FIELDS)

    def test_preview_mode_does_not_change_the_real_setting(self) -> None:
        state = self._serve(demo=True)
        self.assertTrue(self._post(state, "/api/game-info/switch", {"on": True})["enabled"])
        self.assertFalse(state.config.game_info_enabled)
        self.assertFalse(load_config().game_info_enabled)
        self.assertIn(state.get_staging_root(), state.game_info_dir().parents)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_text_from_the_sites_cannot_add_code_to_the_page(self) -> None:
        html = ui.render_console_html("t")

        def part(start: str) -> str:
            at = html.index(start)
            return html[at:html.index("\n}\n", at) + 3]

        nasty = '"><script>x</script>'
        info = {"name": nasty, "summary": nasty, "image": nasty, "url": "javascript:x", "source": nasty,
                "facts": [{"label": nasty, "value": nasty}]}
        js = part("function esc(") + part("function safeHttpsUrl(") + part("function gameInfoHtml(")
        js += f"console.log(gameInfoHtml({json.dumps(info)}) + gameInfoHtml(null));"
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertIn("Nothing was found", out.stdout, out.stderr)
        self.assertNotIn("<script", out.stdout)
        self.assertNotIn("javascript:", out.stdout)


if __name__ == "__main__":
    unittest.main()
