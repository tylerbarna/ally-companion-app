"""Finding a first mod: the right game's mods, the right file, and clear help when the mod loader is missing."""

from __future__ import annotations

import io
import json
import shutil
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.parse
import zipfile
from pathlib import Path
from unittest import mock

from ally_companion.features.capabilities import _detect_loaders_in_local_game_dirs
from ally_companion.features.mods import engines, search, sources
from ally_companion.features.mods.archive import parse_fomod_xml, plan_fomod_install
from ally_companion.features.mods.discovery import classify_moddable_games
from ally_companion.features.mods.engines import (
    apply_mod_profile,
    install_mod_via_transport,
    list_installed_mods,
    resolve_mod_folder,
    save_mod_profile,
    toggle_or_remove_mod_via_transport,
)
from ally_companion.features.mods.search import update_check_message
from ally_companion.features.mods.thunderstore_games import BEPINEX_GAMES
from ally_companion.guides import get_mod_guides
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from ally_companion.web import ui
from tests.test_wave3_mods_ecosystem import _TempHandheldTransport


class _Sites:
    """Stand-ins for Nexus Mods and Thunderstore that remember what they were asked."""

    def __init__(self, broken: str = "") -> None:
        self.asked: list[str] = []
        self.broken = broken

    def __call__(self, req, timeout=0):
        url = req.full_url
        host = urllib.parse.urlsplit(url).netloc
        if self.broken and self.broken in host:
            raise urllib.error.URLError("offline")
        if host == "api.nexusmods.com":
            body = json.loads(req.data)
            self.asked.append(json.dumps(body["variables"]))
            if "games(" in body["query"]:
                name = body["variables"]["f"]["name"][0]["value"]
                nodes = [{"domainName": "stardewvalley"}] if name == "Stardew Valley" else []
                return io.BytesIO(json.dumps({"data": {"games": {"nodes": nodes}}}).encode())
            nodes = [
                {"modId": 2400, "name": "SMAPI - Stardew Modding API", "summary": "", "version": "4.5.2", "downloads": 9000},
                {"modId": 541, "name": "Lookup Anything", "summary": "Press F1", "version": "1.55.0", "downloads": 500},
            ]
            return io.BytesIO(json.dumps({"data": {"mods": {"nodes": nodes}}}).encode())
        self.asked.append(url)
        if "/lethal-company/" not in url:
            raise urllib.error.HTTPError(url, 404, "no such game", {}, io.BytesIO())
        rows = [
            {"name": "BepInEx_Configuration_Manager", "namespace": "p1", "download_count": 800},
            {"name": "BepInExPack_IL2CPP", "namespace": "BepInEx", "download_count": 600},
            {"name": "BepInExPack", "namespace": "BepInEx", "download_count": 900},
            {"name": "MelonLoader", "namespace": "LavaGang", "download_count": 10},
            {"name": "r2modman", "namespace": "ebkr", "download_count": 99999},
            {"name": "Rude", "namespace": "x", "is_nsfw": True, "download_count": 9999},
            {"name": "Too_Many_Emotes", "namespace": "FlipMods", "download_count": 700, "description": "Emotes"},
        ]
        return io.BytesIO(json.dumps({"results": rows}).encode())


SMAPI_PARTS = [
    "Mods/ConsoleCommands/ConsoleCommands.dll", "Mods/ConsoleCommands/manifest.json", "Mods/SaveBackup/SaveBackup.dll",
    "Mods/SaveBackup/manifest.json", "StardewModdingAPI.dll", "StardewModdingAPI.exe", "StardewModdingAPI.exe.config",
    "StardewModdingAPI.runtimeconfig.json", "StardewModdingAPI.xml", "smapi-internal/0Harmony.dll",
    "smapi-internal/VdfConverter.dll", "smapi-internal/config.json", "smapi-internal/i18n/de.json", "steam_appid.txt",
]


def smapi_installer(version: str = "4.5.2", drop: str = "") -> bytes:
    """The layout of the real download, read on 23 December 2026."""
    inner, whole = io.BytesIO(), io.BytesIO()
    with zipfile.ZipFile(inner, "w") as z:
        for f in SMAPI_PARTS:
            if f != drop:
                z.writestr(f, version)
    with zipfile.ZipFile(whole, "w") as z:
        top = f"SMAPI {version} installer/"
        z.writestr(top + "install on Windows.bat", "x")
        z.writestr(top + "internal/linux/install.dat", b"not for this computer")
        z.writestr(top + "internal/windows/SMAPI.Installer.exe", "x")
        z.writestr(top + "internal/windows/install.dat", inner.getvalue())
    return whole.getvalue()


SMAPI_FILES = [
    {"name": "SMAPI-4.5.2-installer-double-zipped.zip", "url": "https://github.com/x/double.zip"},
    {"name": "SMAPI-4.5.2-installer.zip", "url": "https://github.com/x/installer.zip"},
]


class SearchTests(unittest.TestCase):
    def _search(self, adapter: str, game: str, query: str = "", *, online: bool = True, broken: str = ""):
        sites = _Sites(broken)
        search._nexus_domains.clear()
        with (
            mock.patch.object(search.urllib.request, "urlopen", sites),
            mock.patch.object(sources, "fetch_github_latest_release", return_value={"tag": "4.5.2", "assets": SMAPI_FILES}),
        ):
            return search.search_mods(adapter, game, query, online=online), sites.asked

    def test_stardew_mods_are_found_on_nexus_with_the_loader_first(self) -> None:
        out, asked = self._search("smapi", "Stardew Valley")
        self.assertEqual([r["name"] for r in out["results"]], ["SMAPI (Stardew Modding API)", "Lookup Anything"])
        self.assertEqual(out["results"][1]["page_url"], "https://www.nexusmods.com/stardewvalley/mods/541?tab=files")
        self.assertEqual(out["unreachable"], [])
        self.assertIn('"adultContent": [{"value": false', asked[-1] + asked[-2] + asked[0])

    def test_each_game_gets_its_own_mods(self) -> None:
        out, asked = self._search("bepinex", "Lethal Company\u2122", "emotes")
        mods = [r for r in out["results"] if not r.get("is_loader")]
        # No mod managers and nothing adult.
        self.assertEqual([m["name"] for m in mods], ["BepInEx Configuration Manager", "Too Many Emotes", "BepInExPack IL2CPP", "MelonLoader"])
        self.assertEqual(mods[1]["page_url"], "https://thunderstore.io/c/lethal-company/p/FlipMods/Too_Many_Emotes/")
        self.assertFalse([a for a in asked if "riskofrain2" in a])

    def test_a_game_on_thunderstore_gets_its_own_bepinex(self) -> None:
        out, _ = self._search("bepinex", "Lethal Company")
        first = out["results"][0]
        self.assertEqual((first["name"], first["package"], first["is_loader"]), ("BepInEx", "BepInEx-BepInExPack", True))
        self.assertNotIn("package", next(m for m in out["results"] if m["name"] == "MelonLoader"))
        out, _ = self._search("bepinex", "Lethal Company", online=False)
        self.assertEqual(out["results"], [])  # the general download is the wrong build for some games
        self.assertTrue(self._search("bepinex", "Some Unity Game")[0]["results"][0]["is_loader"])

    def test_games_are_recognised_by_steam_number_or_exact_name(self) -> None:
        def adapters(*games):
            return [g["adapter"] for g in classify_moddable_games(list(games))["active"]]

        games = [
            {"name": "VALHEIM\u2122", "store": "steam", "id": "1"},
            {"name": "Renamed by Steam", "store": "steam", "id": "1092790"},  # Inscryption
            {"name": "Some Xbox Game", "store": "xbox", "id": "1092790"},
            {"name": "Hollow Knight: Silksong", "store": "steam", "id": "1030300"},
            {"name": "Hollow Knight", "store": "steam", "id": "367520"},
            {"name": "Valheim Soundtrack", "store": "steam", "id": "2"},
        ]
        self.assertEqual(adapters(*games), ["bepinex", "bepinex", "generic", "bepinex", "hollow-knight", "generic"])
        # Thunderstore's DREDGE files are for Steam's 32-bit version. On Xbox they could stop the game from starting.
        stores = [{"name": n, "store": s, "id": n} for n in ("Inscryption", "DREDGE") for s in ("xbox", "epic")]
        self.assertEqual(adapters(*stores), ["bepinex", "bepinex", "generic", "bepinex"])
        for page, name, steam in BEPINEX_GAMES:
            self.assertRegex(page, r"^[a-z0-9-]+$")
            self.assertRegex(steam, r"^\d*$")
            self.assertTrue(name.strip())

    def test_a_game_without_a_known_loader_is_not_offered_another_games_loader(self) -> None:
        out, _ = self._search("generic", "A Hat in Time")
        self.assertEqual(out, {"results": [], "unreachable": []})

    def test_a_site_that_does_not_answer_is_named_and_the_other_still_counts(self) -> None:
        out, _ = self._search("smapi", "Stardew Valley", broken="thunderstore")
        self.assertEqual(out["unreachable"], ["Thunderstore"])
        self.assertEqual(len(out["results"]), 2)
        out, _ = self._search("bepinex", "Lethal Company", broken="nexusmods")
        self.assertEqual(out["unreachable"], ["Nexus Mods"])

    def test_nothing_is_sent_until_someone_searches(self) -> None:
        out, asked = self._search("smapi", "Stardew Valley", online=False)
        self.assertEqual(asked, [])
        self.assertTrue(out["results"][0]["is_loader"])

    def test_the_windows_file_is_picked_from_a_release(self) -> None:
        def names(*files):
            return {"tag": "1", "assets": [{"name": n, "url": f"https://github.com/x/{n}"} for n in files]}

        cases = {
            "smapi": (names("SMAPI-1-installer-double-zipped.zip", "SMAPI-1-installer.zip"), "SMAPI-1-installer.zip"),
            "balatro": (names("lovely-aarch64-apple-darwin.tar.gz", "lovely-x86_64-pc-windows-msvc.zip"), "lovely-x86_64-pc-windows-msvc.zip"),
            "bepinex": (names("BepInEx_linux_x64_5.zip", "BepInEx_win_x64_5.zip", "BepInEx_win_x86_5.zip"), "BepInEx_win_x64_5.zip"),
            "celeste": (names("lib-stripped.zip", "main.zip"), "Olympus"),
        }
        for adapter, (release, expected) in cases.items():
            with self.subTest(adapter), mock.patch.object(sources, "fetch_github_latest_release", return_value=release):
                self.assertTrue(sources.curated_loaders(adapter, live=True)[0]["download_url"].endswith("/" + expected))


class FirstModTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.game = self.root / "Game"
        self.game.mkdir()
        self.tx = _TempHandheldTransport(extra_env={"APPDATA": str(self.root / "Roaming")})

    def _zip(self, name: str, *files: str) -> Path:
        path = self.root / name
        with zipfile.ZipFile(path, "w") as z:
            for f in files:
                z.writestr(f, "x")
        return path

    def _add(self, archive: Path, adapter: str):
        return install_mod_via_transport(
            self.tx, archive, game_name="Test Game", install_dir=str(self.game), adapter=adapter, dry_run=False,
            preferred_data_root=str(self.root / "data"),
        )

    def _installed(self, adapter: str):
        return list_installed_mods(self.tx, install_dir=str(self.game), adapter=adapter)

    def test_housekeeping_files_are_not_listed_or_switched_as_mods(self) -> None:
        mods = self.game / "Mods"
        for name in ("Real", ".disabled"):
            (mods / name).mkdir(parents=True)
            (mods / name / "manifest.json").write_text("{}", encoding="utf-8")
        (mods / ".ally-mods-state.json").write_text("{}", encoding="utf-8")
        self.assertEqual([m["name"] for m in self._installed("smapi")["mods"]], ["Real"])
        about = {
            "game_id": "1", "game_name": "Test Game", "install_dir": str(self.game), "adapter": "smapi",
            "preferred_data_root": str(self.root / "data"),
        }
        save_mod_profile(self.tx, profile_name="Mine", **about)
        saved = next((self.root / "data").rglob("Mine.json")).read_text(encoding="utf-8")
        self.assertEqual(json.loads(saved)["enabled_mods"], ["Real"])
        (mods / "Later").mkdir()
        apply_mod_profile(self.tx, profile_name="Mine", dry_run=False, **about)
        self.assertEqual(sorted(p.name for p in mods.iterdir()), [".ally-mods-state.json", ".disabled", "Real"])

    def test_a_missing_loader_is_noticed(self) -> None:
        self.assertEqual(self._installed("smapi")["loader"], {"name": "SMAPI", "installed": False})
        self.assertNotIn("loader", self._installed("generic"))
        (self.game / "StardewModdingAPI.exe").touch()
        self.assertTrue(self._installed("smapi")["loader"]["installed"])
        self.game = self.root / "XboxGames" / "Stardew Valley"
        (self.game / "Content").mkdir(parents=True)  # where the Xbox app puts a game
        self.assertFalse(self._installed("smapi")["loader"]["installed"])
        (self.game / "Content" / "StardewModdingAPI.exe").touch()
        listing = self._installed("smapi")
        self.assertTrue(listing["loader"]["installed"])
        self.assertEqual(Path(listing["mod_dir"]), self.game / "Content" / "Mods")

    def test_steam_must_be_told_to_start_the_game_with_smapi(self) -> None:
        self.game = self.root / "Steam" / "steamapps" / "common" / "Stardew Valley"
        self.game.mkdir(parents=True)
        settings = self.root / "Steam" / "userdata" / "123" / "config" / "localconfig.vdf"
        settings.parent.mkdir(parents=True)
        settings.write_text("{}", encoding="utf-8")  # without one, the test would read this computer's own Steam
        self.assertEqual(self._installed("smapi")["loader"], {"name": "SMAPI", "installed": False})  # it comes first
        (self.game / "StardewModdingAPI.exe").touch()
        wanted = f'"{self.game / "StardewModdingAPI.exe"}" %command%'

        def line(stardew: str) -> str:
            settings.write_text(
                '"UserLocalConfigStore"\n{\n"depots" { "413150" "1" }\n"apps"\n{\n"413150"\n{\n"LastPlayed" "5"\n'
                + stardew + '\n}\n"999"\n{\n"LaunchOptions" "StardewModdingAPI.exe"\n}\n}\n}\n', encoding="utf-8")
            before = settings.read_bytes()
            found = self._installed("smapi")["loader"]["start_line"]
            self.assertEqual(settings.read_bytes(), before)  # only looked at
            return found

        self.assertEqual(line(""), wanted)
        self.assertEqual(line('"LaunchOptions" "-windowed {"'), wanted)
        self.assertEqual(line(r'"cloud" { "x" "}" } "LaunchOptions" "\"D:\\Games\\StardewModdingAPI.exe\" %command%"'), "")

        # Once SMAPI is gone, that same line stops Steam from starting the game.
        (self.game / "StardewModdingAPI.exe").unlink()
        self.assertTrue(self._installed("smapi")["loader"]["steam_wants_it"])

        # A copy from another store does not start through Steam.
        self.game = self.root / "GOG" / "Stardew Valley"
        self.game.mkdir(parents=True)
        (self.game / "StardewModdingAPI.exe").touch()
        self.assertEqual(self._installed("smapi")["loader"]["start_line"], "")

    def test_guides_match_the_mods_page(self) -> None:
        root = Path(__file__).resolve().parents[1]
        page = ui.render_console_html("t")
        guides = {g["id"]: " ".join(g["steps"]) for g in get_mod_guides()}
        for name in ("Find My Saves", "Find Mods", "Search", "Add Mod", "Steam Update Settings", "Update Only When Launched",
                     "Profiles & Undo", "Launch Options"):
            with self.subTest(button=name):
                self.assertTrue(any(name in text for text in guides.values()))
                self.assertIn(name.replace("&", "&amp;"), page)
        # Nothing sets this line for you.
        for text in (guides["stardew_valley"], (root / "docs/MOD_MANAGER.md").read_text(encoding="utf-8")):
            self.assertIn("Launch Options", text)
            self.assertIn("%command%", text)
            self.assertNotIn("automatically while keeping achievements", text)
        for text in guides.values():
            self.assertNotRegex(text, r"(?i)\b(snapshot|manifest|buildid|vanilla|FOMOD|archive member|frameworks?)\b")

    def _smapi_installer(self, name: str = "SMAPI-4.5.2-installer.zip", *, version: str = "4.5.2", drop: str = "") -> Path:
        path = self.root / name
        path.write_bytes(smapi_installer(version, drop))
        return path

    def _game_files(self) -> dict[str, bytes]:
        found = {p.relative_to(self.game).as_posix(): p.read_bytes() for p in self.game.rglob("*") if p.is_file()}
        return {k: v for k, v in found.items() if not k.startswith(".ally")}

    def test_smapi_is_put_in_place_from_its_installer_and_can_be_removed(self) -> None:
        game = {"Stardew Valley.exe": b"game", "Stardew Valley.deps.json": b'{"game": 1}', "Mods/Mine/manifest.json": b"{}"}
        for rel, data in game.items():
            (self.game / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.game / rel).write_bytes(data)
        plan = install_mod_via_transport(
            self.tx, self._smapi_installer(), game_name="Stardew Valley", install_dir=str(self.game), adapter="smapi",
            preferred_data_root=str(self.root / "data"),
        )
        self.assertEqual((plan["mod_name"], plan["overwrite_count"], plan["file_count"]), ("SMAPI", 0, len(SMAPI_PARTS) + 1))
        self.assertEqual(self._game_files(), game)  # looking changes nothing

        double = self.root / "from-nexus.zip"
        with zipfile.ZipFile(double, "w") as z:
            z.write(self._smapi_installer(), "SMAPI-4.5.2-installer.zip")
        for archive in (self._smapi_installer(), double):
            with self.subTest(archive.name):
                self._add(archive, "smapi")
                wanted = {**game, **{f: b"4.5.2" for f in SMAPI_PARTS}, "StardewModdingAPI.deps.json": b'{"game": 1}'}
                self.assertEqual(self._game_files(), wanted)
                listed = self._installed("smapi")
                self.assertTrue(listed["loader"]["installed"])
                self.assertEqual([m["name"] for m in listed["mods"]], ["SMAPI", "Mine"])
                toggle_or_remove_mod_via_transport(
                    self.tx, game_name="Stardew Valley", install_dir=str(self.game), adapter="smapi", mod_name="SMAPI",
                    action="remove", dry_run=False, preferred_data_root=str(self.root / "data"),
                )
                self.assertEqual(self._game_files(), game)

    def test_a_newer_smapi_replaces_only_the_one_added_here(self) -> None:
        (self.game / "Stardew Valley.deps.json").write_bytes(b"{}")
        self._add(self._smapi_installer(), "smapi")
        self._add(self._smapi_installer("new.zip", version="4.6.0", drop="smapi-internal/VdfConverter.dll"), "smapi")
        self.assertEqual(self._game_files()["StardewModdingAPI.dll"], b"4.6.0")
        toggle_or_remove_mod_via_transport(
            self.tx, game_name="Stardew Valley", install_dir=str(self.game), adapter="smapi", mod_name="SMAPI",
            action="remove", dry_run=False, preferred_data_root=str(self.root / "data"),
        )
        self.assertEqual(self._game_files(), {"Stardew Valley.deps.json": b"{}"})  # also the part only the old one had

        self._add(self._smapi_installer("again.zip"), "smapi")
        shutil.rmtree(self.game / ".ally_companion_mods")  # now it looks like one put in by SMAPI's installer
        before = self._game_files()
        with self.assertRaisesRegex(SafetyViolationError, "already there, put in by its own installer"):
            self._add(self._smapi_installer(), "smapi")
        self.assertEqual(self._game_files(), before)

    def test_smapi_is_refused_for_an_incomplete_game(self) -> None:
        with self.assertRaisesRegex(SafetyViolationError, "Installed Files and choose Verify"):
            self._add(self._smapi_installer(), "smapi")
        self.assertEqual(self._game_files(), {})

    def test_an_unknown_smapi_installer_is_explained_and_not_copied(self) -> None:
        installer = self._zip("SMAPI.zip", "SMAPI 4 installer/install on Windows.bat", "SMAPI 4 installer/internal/windows/a.dll")
        with self.assertRaisesRegex(SafetyViolationError, "unzip it and open \"install on Windows\""):
            self._add(installer, "smapi")
        with self.assertRaisesRegex(SafetyViolationError, "unzip the file inside it too"):
            self._add(self._zip("double.zip", "SMAPI-4.5.2-installer.zip"), "smapi")
        with self.assertRaisesRegex(SafetyViolationError, "another .zip inside"):
            self._add(self._zip("two.zip", "Some Mod.zip"), "smapi")
        self.assertEqual(list(self.game.rglob("*.*")), [])

    def test_the_page_knows_when_vortex_looks_after_a_game(self) -> None:
        self.assertIs(self._installed("smapi")["vortex"], False)
        (self.game / "Mods").mkdir(exist_ok=True)
        for place in (self.game, self.game / "Mods"):
            listing = place / "vortex.deployment.json"
            for content, expected in (
                ('{"version": 1, "files": [{"relPath": "A/a.dll", "source": "A"}]}', True),
                ('{"version": 1, "files": []}', False),  # after "Purge Mods"
                ("[1]", False),
                ("not a list", False),
            ):
                listing.write_text(content, encoding="utf-8")
                self.assertIs(self._installed("smapi")["vortex"], expected, (place.name, content))
            listing.unlink()

    def test_a_loader_goes_beside_the_game_and_can_be_removed_again(self) -> None:
        # The file lists of the real downloads, read on 23 December 2026.
        page = ["CHANGELOG.md", "README.md", "icon.png", "manifest.json"]
        bepinex = [".doorstop_version", "winhttp.dll", "doorstop_config.ini", "BepInEx/core/BepInEx.dll"]
        cases = (
            ("balatro", "Lovely Injector", ["winmm.dll"], []),
            ("balatro", "Lovely Injector", ["winmm.dll"], [*page, "lovely/config.toml"]),
            ("balatro", "Lovely Injector", ["version.dll"], []),  # before 0.10
            ("bepinex", "BepInEx", bepinex, ["changelog.txt"]),
            ("bepinex", "BepInEx", bepinex, page),
            ("bepinex", "BepInEx", bepinex, [*page, "LICENSE"]),
        )
        for number, (adapter, name, files, extra) in enumerate(cases):
            with self.subTest(number):
                # Some games' packs have a folder with another name, like BepInEx_Valheim_Full.
                inside = {4: "BepInExPack/", 5: "BepInEx_Valheim_Full/"}.get(number, "")
                self._add(self._zip(f"loader{number}.zip", *(inside + f for f in files), *extra), adapter)
                on_disk = sorted(p.relative_to(self.game).as_posix() for p in self.game.rglob("*") if p.is_file())
                self.assertEqual([f for f in on_disk if not f.startswith(".ally")], sorted(files))
                listed = self._installed(adapter)
                self.assertEqual([m["name"] for m in listed["mods"]], [name])
                self.assertTrue(listed["loader"]["installed"])
                toggle_or_remove_mod_via_transport(
                    self.tx, game_name="Test Game", install_dir=str(self.game), adapter=adapter, mod_name=name,
                    action="remove", dry_run=False, preferred_data_root=str(self.root / "data"),
                )
                self.assertFalse(any((self.game / f).exists() for f in files))

    def test_two_versions_of_lovely_never_end_up_side_by_side(self) -> None:
        (self.game / "version.dll").write_bytes(b"old")
        self.assertTrue(self._installed("balatro")["loader"]["installed"])
        with self.assertRaisesRegex(SafetyViolationError, "already in the game's folder .version.dll."):
            self._add(self._zip("lovely.zip", "winmm.dll"), "balatro")
        self.assertFalse((self.game / "winmm.dll").exists())
        (self.game / "version.dll").unlink()
        self._add(self._zip("lovely2.zip", "winmm.dll"), "balatro")
        self._add(self._zip("lovely3.zip", "winmm.dll"), "balatro")  # the same version again is fine
        self.assertTrue((self.game / "winmm.dll").exists())

    def test_balatro_mods_land_where_lovely_looks(self) -> None:
        page = ["README.md", "icon.png", "manifest.json"]
        self._add(self._zip("Steamodded.zip", "version.lua", "lovely/core.toml", "src/core.lua", *page), "balatro")
        self._add(self._zip("DShad-balatroVS.zip", "balatro-vs/winmm.dll", "balatro-vs/lovely/back.toml", *page), "balatro")
        mods = self.root / "Roaming" / "Balatro" / "Mods"
        self.assertTrue((mods / "Steamodded" / "lovely" / "core.toml").is_file())
        self.assertTrue((mods / "balatro-vs" / "lovely" / "back.toml").is_file())
        self.assertEqual(sorted(p.name for p in mods.iterdir() if not p.name.startswith(".")), ["Steamodded", "balatro-vs"])

    def test_unity_mods_land_where_bepinex_looks(self) -> None:
        # The shapes of TooManyEmotes, MonoDetour_BepInEx_5 and RoR2BepInExPack on Thunderstore.
        page = ["README.md", "icon.png", "manifest.json", "LICENSE"]
        self._add(self._zip("Emotes.zip", "plugins/TooManyEmotes.dll", "plugins/Assets/emotes_0", *page), "bepinex")
        self._add(self._zip("Detour.zip", "core/Interop.dll", "patchers/0.Detour.dll", "config/d.cfg", *page), "bepinex")
        self._add(self._zip("Pack.zip", "plugins/RoR2Pack/RoR2Pack.dll", *page), "bepinex")
        for path in (
            "plugins/Emotes/TooManyEmotes.dll", "plugins/Emotes/Assets/emotes_0", "core/Detour/Interop.dll",
            "patchers/Detour/0.Detour.dll", "config/d.cfg", "plugins/RoR2Pack/RoR2Pack.dll",
        ):
            with self.subTest(path):
                self.assertTrue((self.game / "BepInEx" / path).is_file())
        self.assertEqual(sorted(m["name"] for m in self._installed("bepinex")["mods"]), ["Detour", "Emotes", "RoR2Pack"])

    def test_xbox_games_get_mods_beside_the_program(self) -> None:
        self.game = self.root / "XboxGames" / "Inscryption"
        program = self.game / "Content"
        program.mkdir(parents=True)
        (program / "Inscryption.exe").write_bytes(b"x")
        self.assertFalse(self._installed("bepinex")["loader"]["installed"])
        pack = ("BepInExPack/winhttp.dll", "BepInExPack/BepInEx/core/BepInEx.dll")
        self._add(self._zip("BepInEx-BepInExPack.zip", *pack), "bepinex")
        self._add(self._zip("a-Mod.zip", "Mod.dll", "manifest.json"), "bepinex")
        self.assertEqual([p.name for p in self.game.iterdir()], ["Content"])
        self.assertTrue((program / "winhttp.dll").is_file())
        self.assertTrue((program / "BepInEx" / "plugins" / "a-Mod" / "Mod.dll").is_file())
        listing = self._installed("bepinex")
        self.assertTrue(listing["loader"]["installed"])
        self.assertIn("a-Mod", [m["name"] for m in listing["mods"]])
        for start, end in ((r"D:\XboxGames\Blue Prince", r"D:\XboxGames\Blue Prince\Content\BepInEx\plugins"),
                           (r"C:\Games\Blue Prince", r"C:\Games\Blue Prince\BepInEx\plugins")):
            self.assertEqual(resolve_mod_folder(start, "bepinex"), end)

    def test_a_mod_that_brings_its_own_dll_is_still_a_mod(self) -> None:
        self._add(self._zip("Fancy.zip", "Fancy/winmm.dll", "Fancy/main.lua"), "balatro")
        self.assertFalse((self.game / "winmm.dll").exists())
        self.assertTrue((self.root / "Roaming" / "Balatro" / "Mods" / "Fancy" / "main.lua").is_file())


class UpdateMessageTests(unittest.TestCase):
    def test_up_to_date_is_only_said_when_it_was_checked(self) -> None:
        known = [{"id": "a.b", "name": "A Mod", "suggested_update_version": ""}]
        newer = [{"id": "a.b", "name": "A Mod", "suggested_update_version": "2.0"}]
        for adapter, checked, answer, expected in (
            ("smapi", True, known, "up to date"),
            ("smapi", True, newer, "1 update found: A Mod 2.0."),
            ("smapi", True, newer * 6, "6 updates found"),
            ("smapi", True, None, "did not answer"),
            ("smapi", True, [], "does not know"),
            ("smapi", False, [], "no installed mods"),
            ("balatro", False, [], "Only Stardew Valley"),
        ):
            with self.subTest(expected):
                message = update_check_message(adapter, checked, answer, [])
                self.assertIn(expected, message)
                self.assertEqual("up to date" in message, expected == "up to date")


@unittest.skipUnless(shutil.which("node"), "needs Node")
class UpdateButtonTests(unittest.TestCase):
    def test_an_update_is_offered_when_the_folder_is_named_differently(self) -> None:
        html = ui.render_console_html("t")
        at = html.index("function renderInstalledMods(")
        js = """
const els = {}; const document = {getElementById: (id) => els[id] ||= {value: ""}};
const esc = String, safeHttpsUrl = String, TRASH_ICON = "";
const installedMods = [{name: "UIInfoSuite2", unique_id: "Annosz.UiInfoSuite2", enabled: true}];
const modUpdates = new Map([["annosz.uiinfosuite2", {suggested_update_url: "u", suggested_update_version: "9.9"}]]);
const getSelectedGameObj = () => null;
""" + html[at:html.index("\n}\n", at) + 3] + 'renderInstalledMods(); console.log(els.installedModsBody.innerHTML.includes("Get 9.9"));'
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(out.stdout.strip(), "true", out.stderr)
        self.assertIn("modUpdates = new Map(ups.map((u) => [String(u.id)", html)

    def test_hollow_knight_mods_go_where_each_store_keeps_them(self) -> None:
        """Seen on a real handheld: Steam has hollow_knight_Data, the Xbox app Content/Hollow Knight_Data."""
        steam, xbox = r"C:\Steam\common\Hollow Knight", r"C:\XboxGames\Hollow Knight"
        self.assertEqual(resolve_mod_folder(steam, "hollow-knight"), steam + r"\hollow_knight_Data\Managed\Mods")
        self.assertEqual(
            resolve_mod_folder(xbox, "hollow-knight"), xbox + r"\Content\Hollow Knight_Data\Managed\Mods")
        for data in ("hollow_knight_Data", "Hollow Knight_Data"):  # the second is also GOG's
            with self.subTest(data), tempfile.TemporaryDirectory() as tmp:
                game = Path(tmp).resolve() / "Game"
                managed = game / data / "Managed"
                (managed / "Mods" / "Disabled" / "Old Mod").mkdir(parents=True)
                (managed / "Mods" / "QoL").mkdir()
                tx = _TempHandheldTransport()
                found = list_installed_mods(tx, str(game), "hollow-knight")
                self.assertEqual(Path(found["mod_dir"]), managed / "Mods")
                self.assertEqual([m["name"] for m in found["mods"]], ["QoL"])
                self.assertEqual(found["loader"], {"name": "the Modding API", "installed": False})
                self.assertEqual(engines._probe_remote_mod_context(tx, str(game), "hollow-knight"), (str(managed / "Mods"), False))
                self.assertEqual(_detect_loaders_in_local_game_dirs([{"install_dir": str(game)}]), [])
                (managed / "MMHOOK_Assembly-CSharp.dll").write_bytes(b"x")
                self.assertTrue(list_installed_mods(tx, str(game), "hollow-knight")["loader"]["installed"])
                self.assertEqual(_detect_loaders_in_local_game_dirs([{"install_dir": str(game)}]), ["Lumafly"])

    def test_a_failed_look_is_not_an_empty_list(self) -> None:
        for answer in (CommandResult(1, "", "connection lost"), CommandResult(0, "", ""), CommandResult(0, "not json", "")):
            tx = mock.Mock(run_python=mock.Mock(return_value=answer))
            with self.assertRaises(SafetyViolationError):
                list_installed_mods(tx, r"C:\Games\Zork", "generic")

    def test_mod_options_follow_the_mods_own_rules(self) -> None:
        """A step that depends on an earlier answer was always shown, and its usual choice was always added."""
        def _option(name: str, flag: str = "", kind: str = '<type name="Optional"/>') -> str:
            return (f'<plugin name="{name}"><files><file source="{name}.pak" destination="{name}.pak"/></files>'
                    f"<conditionFlags>{flag}</conditionFlags><typeDescriptor>{kind}</typeDescriptor></plugin>")

        def _step(name: str, rule: str, *options: str) -> str:
            return (f'<installStep name="{name}">{rule}<optionalFileGroups><group name="{name}" type="SelectExactlyOne">'
                    f'<plugins>{"".join(options)}</plugins></group></optionalFileGroups></installStep>')

        big = '<flagDependency flag="size" value="4k"/>'
        better_with_4k = (f'<dependencyType><defaultType name="NotUsable"/><patterns><pattern><dependencies>{big}</dependencies>'
                          '<type name="Recommended"/></pattern></patterns></dependencyType>')
        xml = "<config><installSteps>" + "".join((
            _step("Size", "", _option("2K", '<flag name="size">2k</flag>'), _option("4K", '<flag name="size">4k</flag>')),
            _step("Sky", f"<visible>{big}</visible>", _option("Clear"), _option("Cloudy")),
            _step("Rain", f'<visible operator="Or"><fileDependency file="x.esp" state="Active"/><dependencies>{big}'
                  '<flagDependency flag="never set" value=""/></dependencies></visible>', _option("Wet")),
            _step("Signs", "", _option("Plain"), _option("Sharp", kind=better_with_4k)),
        )) + "</installSteps><conditionalFileInstalls><patterns>" + (
            '<pattern><dependencies><fileDependency file="Other.esp" state="Active"/></dependencies>'
            '<files><file source="patch.pak" destination="patch.pak"/></files></pattern>'
            f"<pattern><dependencies><dependencies>{big}</dependencies></dependencies>"
            '<files><file source="nested.pak" destination="nested.pak"/></files></pattern>'
        ) + "</patterns></conditionalFileInstalls></config>"
        names = ["2K", "4K", "Clear", "Cloudy", "Wet", "Plain", "Sharp", "patch", "nested"]
        members = ["fomod/ModuleConfig.xml", *(f"{n}.pak" for n in names)]

        def _added(**picked: list[str]) -> set[str]:
            plan = plan_fomod_install(xml, members, {f"{k[1:]}:0": v for k, v in picked.items()})
            return {dest.removesuffix(".pak") for _, dest in plan}

        self.assertEqual(_added(s0=["2K"], s1=["Cloudy"], s3=["Sharp"]), {"2K", "Plain"})
        self.assertEqual(_added(s0=["4K"], s1=["Cloudy"]), {"4K", "Cloudy", "Wet", "Sharp", "nested"})

        # The questions on the page come from the same rules, going forward and back.
        html = ui.render_console_html("t")
        at = html.index("function fomodMet(")
        js = "let fomodSession;" + html[at:html.index("const FOMOD_HINTS", at)] + f"""
const steps = {json.dumps(parse_fomod_xml(xml)["steps"])};
console.log(JSON.stringify(["2K", "4K"].map((size) => {{
  fomodSession = {{fomod: {{steps}}, selections: {{"0:0": [size]}}, stepIndex: 3}};
  const shown = [0]; for (let i = nextFomodStep(0, 1); i >= 0; i = nextFomodStep(i, 1)) shown.push(i);
  return [shown, nextFomodStep(3, -1), nextFomodStep(-1, 1), fomodGroupsNow()[0].plugins.map((p) => p.type_descriptor)];
}})));"""
        run = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(run.stdout or "null"), [
            [[0, 3], 0, 0, ["Optional", "NotUsable"]], [[0, 1, 2, 3], 2, 0, ["Optional", "Recommended"]],
        ], run.stderr)

    def test_an_error_is_shown_inside_the_open_dialog(self) -> None:
        html = ui.render_console_html("t")
        at = html.index("const shownErrors = ")
        js = """
let refreshProblemShown, note = null, added = null; const esc = String;
const banner = {classList: {toggle() {}}}, box = {lastElementChild: "buttons", insertBefore: (n, b) => { added = [n.textContent, b]; }};
let open = [{querySelector: () => box}];
const document = {getElementById: () => banner, createElement: () => ({setAttribute() {}, scrollIntoView() {}}),
  querySelectorAll: (q) => q === "dialog[open]" ? open : added ? [{remove: () => { added = null; }}] : []};
""" + html[at:html.index('document.addEventListener("close"', at)] + """
const seen = []; const say = (...a) => { showBanner(...a); seen.push(added); };
say("Choose one.", true); say("Done."); say("Bad.", true); say(""); open = []; say("No dialog.", true);
console.log(JSON.stringify(seen));"""
        run = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(run.stdout or "null"), [["Choose one.", "buttons"], None, ["Bad.", "buttons"], None, None], run.stderr)

    def test_games_the_app_does_not_know_are_not_promised_working_mods(self) -> None:
        """160 of the 175 games on a real handheld are like this, and only 5 of those have a Mods folder."""
        html = ui.render_console_html("t")

        def _js(start: str, end: str = "\n}\n") -> str:
            at = html.index(start)
            return html[at:html.index(end, at) + len(end)]

        js = """
const els = {}; const document = {getElementById: (id) => els[id] ||= {value: ""}};
const esc = String, safeHttpsUrl = String, fmtGib = String, TRASH_ICON = "", modUpdates = new Map();
let fomodSession, installedMods = [], installedModDirThere = false, game = {name: "Celeste 64", adapter: "generic"}, asked = "";
const getSelectedGameObj = () => game, countFiles = (n) => `${n} files`, openConfirm = (title, action, body) => { asked = body; };
""" + _js("const MOD_KIND_LABELS", "};\n") + _js("function hasKnownModTool(") + _js("function renderInstalledMods(") + _js("function reviewStagedMod(") + _js("function nextFomodStep(") + """
const page = () => { renderInstalledMods(); return els.installedModsBody.innerHTML; };
const ask = () => { reviewStagedMod({mod_name: "M", target_mod_dir: "D"}, game); return asked; };
const out = {none: page(), ask: ask()};
installedModDirThere = true; out.folder = page();
installedMods = [{name: "M", enabled: true}]; out.added = page();
installedMods = []; installedModDirThere = false; game = {name: "Stardew Valley", adapter: "smapi"};
out.known = page(); out.askKnown = ask();
console.log(JSON.stringify(out));"""
        run = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        out = json.loads(run.stdout)
        self.assertIn("Celeste 64 has no Mods folder", out["none"])
        self.assertIn("Add Mod Anyway", out["none"])
        self.assertIn("does not know whether Celeste 64 looks for mods there", out["ask"])
        self.assertIn("Check on the mod's own page", out["folder"])
        self.assertIn("cannot tell whether this game uses them", out["added"])
        self.assertIn("Drop a .zip or .7z file here", out["known"])
        self.assertNotIn("does not know", out["known"] + out["askKnown"])


if __name__ == "__main__":
    unittest.main()
