"""What the app knows about mods for a game: the lists hold sensible entries, and they lead a mod to the right folder."""

from __future__ import annotations

import base64
import unittest
from typing import Any
from unittest import mock

from ally_companion.features.mods import game_rules, placed
from ally_companion.features.mods.discovery import (
    classify_moddable_games,
    infer_mod_adapter,
    is_anti_cheat_protected,
)
from ally_companion.features.mods.guide_files import check
from ally_companion.features.mods.known_games import ANTI_CHEAT_STEAM_IDS
from ally_companion.features.mods.popular_games import POPULAR_GAMES
from ally_companion.features.mods.thunderstore_games import OTHER_LOADER_GAMES
from ally_companion.web.server import _LAUNCH_PAGE
from ally_companion.web.ui import app_icon, render_console_html


def first_file(members: list[str], *, name: str = "", steam: str = "", folders: tuple[str, ...] = (), marks: dict[str, str] | None = None) -> str:
    """Return where the first file of a mod would go, when somebody just accepts what the app suggests."""
    found = placed.suggest({"folders": list(folders), "marks": marks or {}, "used": []}, members, game_name=name, steam_id=steam, name="Cool")
    if not found:
        return ""
    return placed.end_places(members, name="Cool", folder=found[0]["folder"], own_folder=found[0]["own_folder"])[0]


class TheListsTests(unittest.TestCase):
    def test_each_entry_passes_the_check_for_shared_guides(self) -> None:
        numbers: dict[str, str] = {}
        self.assertGreater(len(POPULAR_GAMES), 80)
        for game in POPULAR_GAMES:
            with self.subTest(game["name"]):
                guide = check({"format": 1, **{k: v for k, v in game.items() if k != "aliases"}})
                for number in guide["steam"]:
                    self.assertNotIn(number, numbers, "two entries for one game")
                    numbers[number] = game["name"]
                self.assertEqual(infer_mod_adapter(game["name"], (guide["steam"] or [""])[0]), "generic", "the app has its own rules for it, so this is never used")
                self.assertFalse(is_anti_cheat_protected(game["name"]))
                self.assertTrue(guide["online"] or not ANTI_CHEAT_STEAM_IDS.intersection(guide["steam"]), "it has to warn about playing online")

    def test_each_text_is_a_plain_sentence(self) -> None:
        for game in POPULAR_GAMES:
            rules = game_rules.rules_for(game["name"], (game.get("steam") or [""])[0])
            assert rules is not None
            for step in game_rules.steps_of(rules):
                with self.subTest(game["name"], step=step["title"]):
                    self.assertRegex(step["text"], r"^[\w\"'.(].*[.)]$")
                    self.assertNotRegex(step["text"], r"\.\.|  |\bNone\b|[<>]| ,|—")
                    self.assertEqual(bool(step["url"]), bool(step["link"]))
            self.assertTrue(game_rules.kind_of(rules), game["name"])

    def test_every_loader_on_thunderstore_has_rules(self) -> None:
        self.assertEqual({loader for *_rest, loader in OTHER_LOADER_GAMES} - set(game_rules._BY_LOADER), set())

    def test_a_game_is_found_by_its_number_and_by_its_name(self) -> None:
        by_number = game_rules.rules_for("whatever it is called here", "489830")
        self.assertIsNotNone(by_number)
        self.assertEqual(game_rules.rules_for("The Elder Scrolls V: Skyrim® Special Edition"), by_number)
        self.assertIsNone(game_rules.rules_for("The Elder Scrolls V: Skyrim Special Edition", "99999999"), "another game on Steam with the same name")
        self.assertIsNone(game_rules.rules_for("Oak Quest", "99999999"))
        self.assertIsNone(game_rules.rules_for(""))


class WhereAModGoesTests(unittest.TestCase):
    def test_just_accepting_puts_the_files_where_the_game_looks(self) -> None:
        skyrim = {"steam": "489830", "folders": ("Data",)}
        cases: dict[str, tuple[dict[str, Any], list[str], str]] = {
            "a plugin": (skyrim, ["Cool.esp"], "Data/Cool.esp"),
            "loose textures": (skyrim, ["textures/a.dds"], "Data/textures/a.dds"),
            "textures inside a folder named after the mod": (skyrim, ["Cool 1.2/textures/a.dds"], "Data/textures/a.dds"),
            "a file that already has Data": (skyrim, ["Data/Cool.esp", "Data/textures/a.dds"], "Data/Cool.esp"),
            "Data inside another folder": (skyrim, ["Cool/Data/Cool.esp"], "Data/Cool.esp"),
            "SKSE64 itself": (skyrim, ["skse64_2_02_06/skse64_loader.exe", "skse64_2_02_06/Data/Scripts/a.pex"], "skse64_loader.exe"),
            "a mod for The Witcher 3": ({"steam": "292030"}, ["modCool/content/x.bundle"], "Mods/modCool/content/x.bundle"),
            "one with Mods in it": ({"steam": "292030"}, ["Mods/modCool/content/x.bundle"], "Mods/modCool/content/x.bundle"),
            "two mods in one file": ({"steam": "292030"}, ["modA/content/x.bundle", "modB/content/y.bundle", "readme.txt"], "Mods/modA/content/x.bundle"),
            "Bannerlord": ({"steam": "261550", "folders": ("Modules",)}, ["Cool/SubModule.xml"], "Modules/Cool/SubModule.xml"),
            "Bannerlord, loose files": ({"steam": "261550", "folders": ("Modules",)}, ["SubModule.xml"], "Modules/Cool/SubModule.xml"),
            "OBSE64 itself": ({"steam": "2623190"}, ["obse64_loader.exe", "obse64.dll"], "OblivionRemastered/Binaries/Win64/obse64_loader.exe"),
            "a plugin inside a folder": (skyrim, ["Cool 1.2/Cool.esp", "Cool 1.2/readme.txt"], "Data/Cool.esp"),
            "XCOM 2 without its expansion": ({"steam": "268500", "folders": ("XComGame",)}, ["Cool/Cool.XComMod"], "XComGame/Mods/Cool/Cool.XComMod"),
            "XCOM 2 with it": ({"steam": "268500", "folders": ("XComGame", "XCom2-WarOfTheChosen")}, ["Cool/Cool.XComMod"], "XCom2-WarOfTheChosen/XComGame/Mods/Cool/Cool.XComMod"),
            "Kerbal Space Program": ({"steam": "220200", "folders": ("GameData",)}, ["Cool-1.0/GameData/Cool/a.cfg", "Cool-1.0/readme.md"], "GameData/Cool/a.cfg"),
            "a song for Beat Saber": ({"steam": "620980"}, ["info.dat", "song.egg"], "Beat Saber_Data/CustomLevels/Cool/info.dat"),
            "an addon": ({"steam": "4000"}, ["cool/lua/a.lua"], "garrysmod/addons/cool/lua/a.lua"),
            "an addon without its own folder": ({"steam": "4000"}, ["lua/a.lua"], "garrysmod/addons/Cool/lua/a.lua"),
            "an addon with two folders": ({"steam": "4000"}, ["lua/a.lua", "maps/b.bsp"], "garrysmod/addons/Cool/lua/a.lua"),
            "MelonLoader itself": ({"name": "Schedule I", "steam": "3164500"}, ["MelonLoader/net6/a.dll", "version.dll"], "MelonLoader/net6/a.dll"),
            "a mod for MelonLoader": ({"name": "Schedule I", "steam": "3164500"}, ["Cool.dll"], "Mods/Cool.dll"),
            "one with its folders": ({"name": "Schedule I", "steam": "3164500"}, ["Mods/Cool.dll", "UserLibs/b.dll"], "Mods/Cool.dll"),
        }
        for what, (game, members, wanted) in cases.items():
            with self.subTest(what):
                self.assertEqual(first_file(members, **game), wanted)

    def test_a_game_that_needs_its_own_tool_gets_no_folder_from_the_list(self) -> None:
        """Resident Evil 4 packs its mods with a tool, and copying the files would do nothing."""
        self.assertEqual(first_file(["natives/stm/a.tex"], steam="2050650"), "")
        notes = placed.notes_for({"marks": {}}, ["natives/stm/a.tex"], game_name="Resident Evil 4", steam_id="2050650")
        self.assertRegex(" ".join(notes), "need Fluffy Mod Manager. Copying their files is not enough")

    def test_mods_outside_the_games_folder_are_said(self) -> None:
        notes = placed.notes_for({"marks": {}}, ["a.erf"], game_name="Dragon Age: Origins", steam_id="17450")
        self.assertRegex(" ".join(notes), "go somewhere else: Documents, BioWare")


class OnThePageTests(unittest.TestCase):
    def test_the_games_bring_their_rules(self) -> None:
        def game(name: str, number: str, **more: Any) -> dict[str, Any]:
            return {"name": name, "id": number, "install_dir": f"D:\\{name}", "store": "steam", **more}

        found = classify_moddable_games([
            game("Skyrim Special Edition", "489830"), game("Stardew Valley", "413150"), game("Oak Quest", "99999999"),
            game("Hades", "x1", store="xbox"), game("Locked", "489830", has_anticheat_binaries=True),
        ])
        rules = {g["name"]: g["mod_rules"] for g in found["active"]}
        self.assertEqual((rules["Skyrim Special Edition"]["kind"], rules["Skyrim Special Edition"]["can_add"]), ("Data folder", True))
        self.assertIn("The Xbox version", [s["title"] for s in rules["Hades"]["steps"]])
        self.assertNotIn("The Xbox version", [s["title"] for s in rules["Skyrim Special Edition"]["steps"]])
        self.assertIsNone(rules["Stardew Valley"], "it has its own guide")
        self.assertIsNone(rules["Oak Quest"])
        self.assertIsNone(found["excluded"][0]["mod_rules"], "no steps for a game that stays locked")

    def test_the_window_has_the_apps_icon_from_the_first_moment(self) -> None:
        """Edge shows a globe in the taskbar for a page without one. The handheld uses an Edge window."""
        self.assertEqual(base64.b64decode(app_icon().removeprefix("data:image/png;base64,"))[:8], b"\x89PNG\r\n\x1a\n")
        for page in (render_console_html("t"), _LAUNCH_PAGE.format(light="#fff", dark="#000", icon=app_icon())):
            head = page[:page.index("</head>")]
            self.assertRegex(head, r'<link rel="icon" type="image/png"[^>]* href="data:image/png;base64,')

    def test_a_missing_loader_is_noticed_from_its_files(self) -> None:
        name, files, page, by_all, can_be_added = game_rules.loader_files("", "489830") or ["", [], "", None, None]
        self.assertEqual((name, files, by_all, can_be_added), ("SKSE64", ["skse64_loader.exe"], False, True))
        self.assertTrue(page.startswith("https://"))
        self.assertIsNone(game_rules.loader_files("Mount & Blade II: Bannerlord", "261550"))
        with mock.patch.object(game_rules, "rules_for", return_value=None):
            self.assertIsNone(game_rules.loader_files("x"))



class WorkshopTests(unittest.TestCase):
    def test_games_with_only_a_workshop(self) -> None:
        from ally_companion.features.mods.known_games import ANTI_CHEAT_STEAM_IDS
        from ally_companion.features.mods.workshop_games import WORKSHOP_GAMES

        numbers = [n for n, _ in WORKSHOP_GAMES]
        self.assertGreater(len(numbers), 500)
        self.assertEqual(len(set(numbers)), len(numbers))
        self.assertFalse(ANTI_CHEAT_STEAM_IDS.intersection(numbers))
        only = next(n for n in numbers if (game_rules.rules_for("", n) or {})["source"] == "steam")
        shown = game_rules.describe("Some game", only) or {}
        self.assertEqual((shown["kind"], shown["can_add"]), ("Steam Workshop", False))
        self.assertIn("Subscribe", shown["steps"][0]["text"])
        name = dict(WORKSHOP_GAMES)[only]
        self.assertIsNone(game_rules.rules_for(name, ""))  # another store's version has no Workshop


if __name__ == "__main__":
    unittest.main()
