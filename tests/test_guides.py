"""Guides that people write: the check, keeping them, sharing them, and fetching approved ones."""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from ally_companion import updates
from ally_companion.features.mods import community_games, game_rules, own_guides
from ally_companion.features.mods.guide_files import (
    MAX_BYTES,
    GuideError,
    as_text,
    check,
    check_folder,
    file_name,
    main,
    read,
)

ROOT = Path(__file__).resolve().parents[1]
GOOD = {
    "format": 1, "name": "Made Up Quest", "steam": ["99999901"],
    "places": [{"folder": "Mods", "endings": [".pak"], "what": "mods ending in .pak"}],
    "loader": {"name": "Quest Loader", "url": "https://github.com/someone/quest-loader", "needed": "some"},
    "steps": ["Switch the mod on in the game's Mods menu."], "sources": ["https://github.com/someone/quest-loader"],
}


def but(**changes: object) -> dict:
    return {**copy.deepcopy(GOOD), **changes}


class Kept(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name)
        env = mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": folder.name})
        env.start()
        self.addCleanup(env.stop)


class CheckTests(unittest.TestCase):
    def problems(self, data: object, *, to_share: bool = False) -> str:
        with self.assertRaises(GuideError) as caught:
            check(data, to_share=to_share)
        return " ".join(caught.exception.problems)

    def test_a_good_guide_stays_the_same_however_often_it_is_read(self) -> None:
        guide = check(GOOD, to_share=True)
        text = as_text(guide)
        self.assertEqual(as_text(read(text.encode(), to_share=True)), text)
        self.assertEqual(json.loads(text)["places"], GOOD["places"])

    def test_folders_outside_the_game_are_refused(self) -> None:
        for folder in ("../Other", "Mods/../../x", "C:\\Games\\Mods", "\\\\pc\\share", "/etc", "Mods/con", ".ally_companion_mods/placed", "a:b", "Mods/x.", "Mo*ds", "ALLY_C~1/placed"):
            with self.subTest(folder):
                self.assertTrue(self.problems(but(places=[{"folder": folder, "what": "mods"}])))
        check(but(places=[{"folder": "Game/Paks/~mods", "what": "x"}]))
        self.assertEqual(check(but(places=[{"folder": "Data\\Mods\\", "what": "x"}]))["places"][0]["folder"], "Data/Mods")

    def test_links_that_could_mislead_are_refused(self) -> None:
        for url in ("http://github.com/a", "javascript:alert(1)", "https://user" + "@github.com/a", "https://192.0.2.1/a", "https://bit.ly/x", "https://localhost/a",
                    "https://github.com/a/tool.exe", "https://github.com:8080/a", "https://github.com/a b", "https://gіthub.com/a", "https://x.com\\@github.com/", "data:text/html,x",
                    "https://xn--gthub-n4a.com/x", "https://github.com%2eevil.com/", "https://127.1/x", "https://0177.0.0.1/", "https://localhost./a", "https://router.local/a",
                    "https://bit.ly./x", "https://git.io/x", "https://steamcommunity.com/linkfilter/?url=evil.com", "https://www.google.com/url?q=https%3A%2F%2Fevil.com",
                    "https://www.youtube.com/redirect?q=evil.com", "https://www.google.com/url?q=//evil.com", "https://a.com/setup.%252565xe", "https://evil.com:0/", "https://127.0.0.1.nip.io/", "https://a.com/setup.exe/", "https://a.com/setup.ex%65", "https://a.com/setup.exe;x", "https://a.com/get?f=setup.exe", "https://a.com/x.lnk", "https://a.com/x.tar.gz"):
            with self.subTest(url):
                self.assertTrue(self.problems(but(sources=[url])))
                self.assertTrue(self.problems(but(loader={"name": "L", "url": url, "needed": "all"})))

    def test_texts_can_hide_nothing(self) -> None:
        for text in ("Get it from https://evil.example", "See www.evil.example", "Open evil-mods.com first", "Open evil-mods.dev first", "Open evil-mods\u3002com first", "Get 192.0.2.5/x first", "a\u202eb", "a\u200bb", "one\ntwo", "<b>bold</b>", "x" * 400, 5):
            with self.subTest(text):
                self.assertTrue(self.problems(but(steps=[text])))
        for fine in ("Start skse64_loader.exe, not the game.", "Use the version for 1.6.1170.", "Put them in Documents, My Games."):
            self.assertEqual(check(but(steps=[fine]))["steps"], [fine])

    def test_strange_files_are_refused_and_never_crash(self) -> None:
        for data in (None, [], "x", 5, {}, but(extra=1), but(format=2), but(steam=["12a"]), but(steam="1"), but(places="Mods"), but(places=[5]), but(tool=5), but(loader="x"),
                     but(workshop="yes"), but(places=[GOOD["places"][0]] * 2), but(steps=["a"] * 9), but(copying_works=False, steps=[]), but(places=[], loader=None)):
            with self.subTest(data):
                self.assertTrue(self.problems(data))
        for raw in (b"", b"{", b"\xff\xfe", b"[" * 5000, b'{"name": "a", "name": "b"}', b" " * (MAX_BYTES + 1)):
            with self.subTest(raw[:10]), self.assertRaises(GuideError):
                read(raw)

    def test_sharing_asks_for_more(self) -> None:
        self.assertIn("link", self.problems(but(sources=[]), to_share=True))
        self.assertIn("github.com", self.problems(but(sources=["https://someone.github" + ".io/docs"]), to_share=True))
        self.assertIn("what goes there", self.problems(but(places=[{"folder": "Mods"}]), to_share=True))
        self.assertIn("anti-cheat", self.problems(but(name="VALORANT"), to_share=True))
        self.assertIn("warning", self.problems(but(name="Elden Ring", steam=["1245620"]), to_share=True))
        check(but(name="Elden Ring", steam=["1245620"], online="Play offline with mods."), to_share=True)
        self.assertIn("already", self.problems(but(name="Stardew Valley", steam=["413150"]), to_share=True))
        check(but(sources=[], places=[{"folder": "Mods"}]))

    def test_nothing_in_a_file_makes_the_check_crash(self) -> None:
        deep = "[" * 1500 + "]" * 1500
        for raw in ('{"name": "X", "steam": ["\\ud800"]}', '{"name": "X", "places": [{"folder": "a", "endings": ["\\ud800"]}]}',
                    f'{{"name": "X", "loader": {{"name": "L", "url": "https://a.com/", "needed": {deep}}}}}', f'{{"name": "X", "steam": [{deep}]}}', f'{{"name": {deep}}}'):
            with self.subTest(raw[:60]), self.assertRaises(GuideError):
                read(raw.encode())

    def test_honest_guides_are_not_refused(self) -> None:
        for step in ("For Xbox users, the folder is Content.", "Look in C:\\Users\\Public\\Documents.", "Start setup.sh first.", "Start the game with -cmd in Launch Options.", "Start MTS.cmd."):
            check(but(steps=[step]), to_share=True)
        for name, steam in (("Rim World", "294100"), ("Fallout4", "377160"), ("巫师 3：狂猎", "292030")):
            check(but(name=name, steam=[steam]), to_share=True)
        for url in ("https://web.archive.org/web/2020/https://a.com/mods", "https://github.com/a/b/blob/main/index.js", "https://www.pcgamingwiki.com/wiki/Dinput8.dll"):
            check(but(sources=[url]), to_share=True)

    def test_nobody_takes_over_another_game(self) -> None:
        for name in ("Tiny Special Quest", "V"):
            self.assertIn("belongs to", self.problems(but(name=name, steam=["489830"]), to_share=True))
        self.assertIn("has the number 292030", self.problems(but(name="The Witcher 3: Wild Hunt", steam=[]), to_share=True))
        self.assertIn("belongs to", self.problems(but(name="Tiny Game", steam=["99999903", "489830"]), to_share=True))
        self.assertIn("belongs to Stardew Valley", self.problems(but(steam=["99999901", "413150"]), to_share=True))
        self.assertIn("Four", self.problems(but(steam=[str(99999900 + n) for n in range(5)]), to_share=True))
        check(but(name="Skyrim Special Edition", steam=["489830"]), to_share=True)

    def test_what_should_not_become_public(self) -> None:
        jane = "jane"  # put together here, because the repository has no home folders in it
        for change in ({"outside": f"C:\\Users\\{jane}\\Documents\\X"}, {"steps": [f"Look in /home/{jane} first."]}, {"online": "Ask jane@example.com first."}):
            self.assertRegex(self.problems(but(**change), to_share=True), "Leave out|web address")
        self.assertIn("commands", self.problems(but(steps=["Open PowerShell and type this."]), to_share=True))

    def test_the_folder_check_that_github_runs(self) -> None:
        self.assertEqual(check_folder(ROOT / "game-guides")[1], [])
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "made-up-quest-99999901.json").write_text(as_text(check(GOOD)), encoding="utf-8")
            self.assertEqual(main([name]), 0)
            (folder / "other.json").write_text(as_text(check(GOOD)), encoding="utf-8")
            (folder / "run.py").write_text("", encoding="utf-8")
            text = " ".join(check_folder(folder)[1])
            self.assertEqual(main([name]), 1)
        for word in ("same game", "has to be named made-up-quest-99999901.json", "run.py"):
            self.assertIn(word, text)

    def test_file_names(self) -> None:
        self.assertEqual(file_name("Baldur's Gate 3: Définitive"), "baldurs-gate-3-definitive.json")
        self.assertEqual(file_name("../../x"), "x.json")
        self.assertNotEqual(file_name("黑神话"), file_name("原神"))
        self.assertRegex(file_name("龍"), r"^game-[0-9a-f]{8}\.json$")
        self.assertEqual(file_name("Resident Evil 4", ["2050650"]), "resident-evil-4-2050650.json")
        self.assertEqual(file_name("Nul"), "nul-game.json")


class KeptTests(Kept):
    def test_an_own_guide_counts_at_once_and_goes_away_again(self) -> None:
        self.assertIsNone(game_rules.rules_for("Made Up Quest"))
        own_guides.save(GOOD)
        for name, steam in (("Made Up Quest", ""), ("Other name", "99999901"), ("made up QUEST", "")):
            self.assertEqual((game_rules.rules_for(name, steam) or {}).get("source"), "own")
        shown = game_rules.describe("Made Up Quest") or {}
        self.assertEqual((shown["source"], shown["can_add"], shown["kind"]), ("own", True, "Mods folder"))
        self.assertTrue(own_guides.remove("Made Up Quest"))
        self.assertIsNone(game_rules.rules_for("Made Up Quest"))
        self.assertFalse(own_guides.remove("Made Up Quest"))

    def test_an_own_guide_wins_over_the_one_in_the_app(self) -> None:
        self.assertEqual((game_rules.rules_for("", "489830") or {})["source"], "guides")
        own_guides.save(but(name="The Elder Scrolls V: Skyrim Special Edition", steam=["489830"]))
        self.assertEqual((game_rules.rules_for("", "489830") or {})["places"][0]["folder"], "Mods")

    def test_the_form_starts_with_what_is_known_and_can_be_saved_as_it_is(self) -> None:
        for steam in ("489830", "2050650", "1222670", "271590"):
            rules = game_rules.rules_for("", steam) or {}
            start = own_guides.describe_form(rules["name"], rules)
            guide = own_guides.save({"format": 1, "name": rules["name"], **start})
            self.assertEqual([p["folder"] for p in guide["places"]], [p["folder"] for p in rules["places"]])
        self.assertEqual(own_guides.describe_form("Unheard of", None), {})

    def test_a_remake_with_the_same_name_has_its_own_guide(self) -> None:
        for steam, folder in (("254700", "Old"), ("2050650", "New")):
            own_guides.save(but(name="Resident Evil 4", steam=[steam], places=[{"folder": folder}]))
        for steam, folder in (("254700", "Old"), ("2050650", "New")):
            self.assertEqual((game_rules.rules_for("Resident Evil 4", steam) or {})["places"][0]["folder"], folder)
            self.assertEqual(own_guides.describe_form("Resident Evil 4", None, steam)["places"][0]["folder"], folder)
        self.assertTrue(own_guides.remove("Resident Evil 4", "254700"))
        self.assertIsNotNone(own_guides.own("Resident Evil 4", "2050650"))
        with mock.patch.object(community_games, "COMMUNITY_GUIDES", (but(name="Resident Evil 4", steam=["254700"]),)):
            self.assertIn("/new/main?", own_guides.share(but(name="Resident Evil 4", steam=["2050650"]))["url"])
        for name in ("黑神话", "原神"):
            own_guides.save(but(name=name, steam=[], online=name))
        self.assertEqual((game_rules.rules_for("黑神话") or {})["online"], "黑神话")

    def test_a_copy_from_another_store_keeps_apart_from_the_steam_one(self) -> None:
        for steam, folder in (("254700", "Old"), ("2050650", "New")):
            own_guides.save(but(name="Resident Evil 4", steam=[steam], places=[{"folder": folder}]))
        for name in ("Resident Evil 4", "Resident Evil 4\u2122"):  # the form shows the guide that Add Mod uses
            used = (game_rules.rules_for(name) or {})["places"][0]["folder"]
            self.assertEqual(own_guides.describe_form(name, None)["places"][0]["folder"], used)
        own_guides.save(but(name="Resident Evil 4", steam=[], places=[{"folder": "Gog"}]))
        found = {s: (game_rules.rules_for("Resident Evil 4", s) or {})["places"][0]["folder"] for s in ("", "254700", "2050650")}
        self.assertEqual(found, {"": "Gog", "254700": "Old", "2050650": "New"})
        self.assertTrue(own_guides.remove("RESIDENT EVIL 4"))
        self.assertEqual(own_guides.status(enabled=False)["own"], 2)

    def test_after_a_busy_moment_the_guides_count_again(self) -> None:
        own_guides.save(GOOD)
        own_guides._seen = None
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("held by a virus scanner")):
            self.assertIsNone(game_rules.rules_for("Made Up Quest"))
        self.assertIsNotNone(game_rules.rules_for("Made Up Quest"))

    def test_what_the_app_shares_passes_the_check_on_github(self) -> None:
        for public, mine in (([], ["99999901"]), (["99999901", "99999902", "99999903"], ["99999903", "99999904", "99999905"]), (["99999901"], [])):
            with self.subTest(public), mock.patch.object(community_games, "COMMUNITY_GUIDES", (but(steam=public),)), tempfile.TemporaryDirectory() as folder:
                out = own_guides.share(but(steam=mine))
                (Path(folder) / Path(out["file"]).name).write_text(out["text"], encoding="utf-8")
                self.assertEqual(check_folder(Path(folder))[1], [])
                self.assertIn("/edit/main/", out["url"])
        self.assertEqual(json.loads(own_guides.share(but(name="The Witcher 3: Wild Hunt", steam=[]))["text"])["steam"], ["292030"])

    def test_a_file_that_cannot_be_opened_just_now_is_never_written_over(self) -> None:
        own_guides.save(GOOD)
        own_guides._seen = None
        with mock.patch.object(Path, "read_text", side_effect=PermissionError("held by a virus scanner")):
            self.assertIsNone(own_guides.own("Made Up Quest"))
            with self.assertRaisesRegex(Exception, "nothing was saved"):
                own_guides.save(but(name="Another", steam=[]))
        self.assertIsNotNone(own_guides.own("Made Up Quest"))
        (self.home / "mod-guides.json").write_text("{ half", encoding="utf-8")
        own_guides.save(but(name="Another", steam=[]))
        self.assertEqual((self.home / "mod-guides-damaged.json").read_text(encoding="utf-8"), "{ half")

    def test_a_damaged_file_or_a_guide_from_a_newer_version_is_no_problem(self) -> None:
        path = self.home / "mod-guides.json"
        for raw in ("{", "[]", '{"own": 5, "fetched": [], "sha": 3, "checked_at": "x"}'):
            path.write_text(raw, encoding="utf-8")
            self.assertIsNone(own_guides.own("Made Up Quest"))
        path.write_text(json.dumps({"own": {"later.json": {"format": 9, "name": "Later"}}}), encoding="utf-8")
        own_guides.save(GOOD)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["own"]["later.json"]["format"], 9)

    def test_sharing_opens_a_filled_in_page_and_sends_nothing(self) -> None:
        with mock.patch.object(updates, "_open", side_effect=AssertionError("asked the internet")):
            out = own_guides.share(GOOD)
        parts = urllib.parse.urlsplit(out["url"])
        query = urllib.parse.parse_qs(parts.query)
        self.assertEqual((parts.scheme, parts.netloc, parts.path), ("https", "github.com", f"/{updates.REPO}/new/main"))
        self.assertEqual(query["filename"], ["game-guides/made-up-quest-99999901.json"])
        self.assertEqual(query["value"], [out["text"]])
        long = own_guides.share(but(steps=["é" * 290] * 6))
        self.assertNotIn("value=", long["url"])
        self.assertIn("é" * 290, long["text"])

    def test_a_correction_says_what_changed(self) -> None:
        rules = game_rules.rules_for("Skyrim", "489830", own=False)
        old = own_guides.describe_form("The Elder Scrolls V: Skyrim Special Edition", rules)
        guide = {**old, "format": 1, "name": "The Elder Scrolls V: Skyrim Special Edition", "sources": ["https://github.com/a/b"], "tried": True}
        self.assertEqual(own_guides.share(guide, rules)["changes"], "", "nothing is different")
        guide["steps"] = [*old["steps"][1:], "Ask `@somebody` first."]
        out = own_guides.share(guide, rules)
        self.assertIn("/new/main?", out["url"], "the old one came with the app, so there is no file yet")
        self.assertIn("is now `Ask '@somebody' first.`", out["changes"])
        self.assertIn(old["steps"][0], out["changes"])
        self.assertNotIn(old["steps"][1], out["changes"], "this step stayed the same")
        self.assertIn("Yes, I added", out["changes"])
        self.assertEqual(out["changes"].count("- "), 2, "one change and one page")
        template = (ROOT / ".github/PULL_REQUEST_TEMPLATE/guide_correction.md").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^\*\*[^*]+\*\*", out["changes"], re.MULTILINE), re.findall(r"^\*\*[^*]+\*\*", template, re.MULTILINE))
        self.assertEqual(own_guides.share(GOOD, None)["changes"], "")

    def test_a_correction_goes_into_the_file_that_is_there(self) -> None:
        with mock.patch.object(community_games, "COMMUNITY_GUIDES", (GOOD,)):
            out = own_guides.share(but(name="Made Up Quest: Gold Edition"))
        self.assertEqual(urllib.parse.urlsplit(out["url"]).path, f"/{updates.REPO}/edit/main/game-guides/made-up-quest-99999901.json")
        self.assertEqual((out["file"], json.loads(out["text"])["name"]), ("game-guides/made-up-quest-99999901.json", "Made Up Quest"))


class FetchTests(Kept):
    def setUp(self) -> None:
        super().setUp()
        self.files: dict[str, bytes] = {"made-up-quest-99999901.json": as_text(check(GOOD)).encode()}
        self.asked: list[str] = []

    def fetch(self, listing: object = None) -> dict[str, int]:
        found = [{"type": "file", "name": n, "sha": own_guides._git_sha(raw)} for n, raw in self.files.items()] if listing is None else listing

        def get(name: str, *, timeout: float) -> bytes:
            self.asked.append(name)
            return self.files[name]

        with mock.patch.object(updates, "_ask_github", return_value=found):
            return own_guides.fetch(get=get)

    def test_new_and_changed_guides_come_once_and_removed_ones_go(self) -> None:
        self.assertEqual(self.fetch(), {"new": 1, "all": 1, "refused": 0})
        self.assertEqual((game_rules.rules_for("Made Up Quest") or {})["source"], "community")
        self.assertEqual(self.fetch()["new"], 0)
        self.assertEqual(self.asked, ["made-up-quest-99999901.json"])
        self.files["made-up-quest-99999901.json"] = as_text(check(but(online="Play offline."))).encode()
        self.assertEqual(self.fetch()["new"], 1)
        self.assertEqual((game_rules.rules_for("Made Up Quest") or {})["online"], "Play offline.")
        own_guides.save(but(online="Mine."))
        self.assertEqual((game_rules.rules_for("Made Up Quest") or {})["online"], "Mine.")
        self.files.clear()
        self.assertEqual(self.fetch()["all"], 0)
        self.assertEqual((game_rules.rules_for("Made Up Quest") or {})["online"], "Mine.")

    def test_a_bad_guide_stays_away_and_the_others_still_come(self) -> None:
        self.files["bad.json"] = json.dumps(but(name="Bad", places=[{"folder": "../x"}])).encode()
        self.files["wrong-name.json"] = self.files["made-up-quest-99999901.json"]
        self.files["valorant.json"] = json.dumps(but(name="VALORANT", steam=[])).encode()
        self.assertEqual(self.fetch(), {"new": 1, "all": 1, "refused": 3})

    def test_trouble_on_the_way_loses_nothing(self) -> None:
        self.fetch()
        old = [{"type": "file", "name": "made-up-quest-99999901.json", "sha": "0" * 40}]
        self.assertEqual(self.fetch(old), {"new": 0, "all": 1, "refused": 1}, "GitHub still hands out the older file")
        self.assertIsNotNone(game_rules.rules_for("Made Up Quest"))
        second = as_text(check(but(name="Second Quest", steam=["99999902"]))).encode()
        listing = [{"type": "file", "name": n, "sha": own_guides._git_sha(raw)} for n, raw in (("a-third-one.json", b"x"), ("second-quest-99999902.json", second))]

        def get(name: str, *, timeout: float) -> bytes:
            if name == "a-third-one.json":
                raise updates.UpdateError("The connection was cut.")
            return second

        with mock.patch.object(updates, "_ask_github", return_value=listing):
            self.assertEqual(own_guides.fetch(get=get)["new"], 1)

    def test_a_dead_connection_is_not_asked_a_thousand_times(self) -> None:
        self.fetch()
        listing = [{"type": "file", "name": f"a{n}.json", "sha": "0" * 40} for n in range(900)] + [{"type": "file", "name": "made-up-quest-99999901.json", "sha": "1" * 40}]
        get = mock.Mock(side_effect=updates.UpdateError("The connection was cut."))
        with mock.patch.object(updates, "_ask_github", return_value=listing), self.assertRaises(updates.UpdateError):
            own_guides.fetch(get=get)
        self.assertEqual(get.call_count, 3)
        self.assertIsNotNone(game_rules.rules_for("Made Up Quest"), "it was not reached, so the older one stays")

    def test_a_file_that_is_not_the_listed_one_is_refused(self) -> None:
        self.assertEqual(self.fetch([{"type": "file", "name": "made-up-quest-99999901.json", "sha": "0" * 40}])["refused"], 1)

    def test_strange_answers_do_nothing(self) -> None:
        for answer in (None, {}, "x"):  # nothing is taken away because of it
            with self.assertRaises(updates.UpdateError):
                self.fetch(answer or {})
        for answer in ([], [5, None, {"name": "../x.json", "sha": "0" * 40, "type": "file"}, {"type": "dir", "name": "a.json", "sha": "0" * 40}]):
            self.assertEqual(self.fetch(answer), {"new": 0, "all": 0, "refused": 0})
        self.assertEqual(self.asked, [])

    def test_without_internet_the_old_ones_stay_and_it_waits_a_day(self) -> None:
        self.fetch()
        with mock.patch.object(updates, "_ask_github", side_effect=updates.UpdateError("GitHub could not be reached.")), self.assertRaises(updates.UpdateError):
            own_guides.fetch()
        self.assertIsNotNone(game_rules.rules_for("Made Up Quest"))
        self.assertFalse(own_guides.fetch_is_due())
        self.assertTrue(own_guides.fetch_is_due(now=own_guides._load()["checked_at"] + 25 * 3600))

    def test_after_an_update_of_the_app_its_own_guides_count_and_personal_ones_stay(self) -> None:
        self.fetch()
        own_guides.save(but(name="My Game", steam=[]))
        with mock.patch.object(own_guides, "__version__", "99.0.0"):
            own_guides._seen = None
            self.assertEqual(own_guides.status(enabled=True), {"enabled": True, "fetched": 0, "own": 1, "checked_at": 0, "due": True})

    def test_it_is_off_until_somebody_turns_it_on(self) -> None:
        from ally_companion.config import CompanionConfig, load_config, save_config

        self.assertFalse(CompanionConfig().guide_fetch_enabled)
        self.assertFalse(own_guides.status(enabled=False)["due"])
        cfg = load_config()
        cfg.guide_fetch_enabled = True
        save_config(cfg)
        self.assertTrue(load_config().guide_fetch_enabled)


class PageTests(unittest.TestCase):
    def test_the_page_says_that_guides_come_from_the_community(self) -> None:
        from ally_companion.web.ui import render_console_html

        html = render_console_html(token="t")
        self.assertRegex(html, r'GUIDE_NOTE = "Guides come from the community')
        for name in set(re.findall(r'guideField\("(\w+)"\)', html)):
            self.assertIn(f'id="{name}"', html)


if __name__ == "__main__":
    unittest.main()
