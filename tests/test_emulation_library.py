"""Emulated game library, game uploads and the EmuDeck guide."""

from __future__ import annotations

import http.client
import json
import re
import shutil
import subprocess
import tempfile
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from ally_companion.config import CompanionConfig
from ally_companion.features import roms
from ally_companion.guides.emudeck import render_emudeck_steps
from ally_companion.safety import SafetyViolationError
from ally_companion.web.server import create_server
from ally_companion.web.ui import render_console_html
from tests.test_audit_web_security import _console_post, _IsolatedTestCase, _serving
from tests.test_wave3_mods_ecosystem import _TempHandheldTransport


def _systeminfo(name: str, exts: str) -> str:
    return f"System name:\nx\n\nFull system name:\n{name}\n\nSupported file extensions:\n{exts}\n\nStart command:\nx\n"


class TestRomLibrary(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "Emulation"
        self.old = self.base / "Old"
        self._write("roms/snes/systeminfo.txt", _systeminfo("Super Nintendo", ".sfc .SFC .zip .ZIP"))
        self._write("roms/psx/systeminfo.txt", _systeminfo("Sony PlayStation", ".cue .CUE .chd .CHD"))
        self.tx = _TempHandheldTransport(extra_env={"USERPROFILE": str(self.base), "APPDATA": str(self.base / "Roaming")})
        env = mock.Mock(emulation_roots=[str(self.root), str(self.old)])
        patcher = mock.patch.object(roms, "discover_environment", return_value=env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def _write(self, rel: str, data: str | bytes, root: Path | None = None) -> Path:
        path = (root or self.root) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        return path

    def test_lists_games_with_names_and_counts_a_disc_once(self) -> None:
        self._write("roms/snes/Crystal Saga (USA).sfc", b"x" * 10)
        self._write("roms/snes/folder/Second.zip", b"x" * 5)
        self._write("roms/snes/notes.txt", "not a game")
        self._write("roms/snes/Crystal Saga (USA).sfc.part.12", b"half")
        self._write("roms/snes/media/covers/a.zip", b"picture")
        self._write("roms/psx/Rally.cue", 'FILE "Rally (Track 1).bin" BINARY\nFILE "Rally (Track 2).bin" BINARY\n')
        self._write("roms/psx/Rally (Track 1).bin", b"x" * 100)
        self._write("roms/psx/Rally (Track 2).bin", b"x" * 100)
        self._write("roms/snes/Extra.zip", b"x", root=self.old)
        self._write("bios/scph5501.bin", bytes(524288))
        lists = self.base / "EmuDeck" / "EmulationStation-DE" / "ES-DE" / "gamelists" / "snes" / "gamelist.xml"
        lists.parent.mkdir(parents=True)
        lists.write_text(
            '<?xml version="1.0"?>\n<alternativeEmulator><label>x</label></alternativeEmulator>\n<gameList><game>'
            "<path>./folder/Second.zip</path><name>The Second Game</name></game></gameList>",
            encoding="utf-8",
        )
        lib = roms.list_rom_library(self.tx)
        by_file = {g["file"]: g for g in lib["games"]}
        self.assertEqual(set(by_file), {"Crystal Saga (USA).sfc", "folder/Second.zip", "Rally.cue"})
        self.assertEqual(by_file["Crystal Saga (USA).sfc"]["title"], "Crystal Saga")
        self.assertEqual(by_file["folder/Second.zip"]["title"], "The Second Game")
        self.assertGreater(by_file["Rally.cue"]["bytes"], 200)
        self.assertEqual(lib["total_games"], 3)
        self.assertEqual({s["id"]: s["name"] for s in lib["systems"]}, {"snes": "Super Nintendo", "psx": "Sony PlayStation"})
        self.assertEqual([o["count"] for o in lib["other_folders"]], [1])
        self.assertEqual({b["system"] for b in lib["bios"] if b["found"]}, {"psx"})

    def test_empty_folder_offers_common_consoles_and_limit_is_reported(self) -> None:
        lib = roms.shape_library({"root": "D:\\Emulation", "systems": [], "games": []})
        self.assertIn("snes", {s["id"] for s in lib["systems"] if s["accepts_uploads"]})
        self.assertEqual(roms.shape_library({"root": "", "systems": [], "games": []})["systems"], [])
        for n in range(3):
            self._write(f"roms/snes/g{n}.sfc", b"x")
        lib = roms.list_rom_library(self.tx, limit=2)
        self.assertEqual((len(lib["games"]), lib["total_games"], lib["truncated"]), (2, 3, True))

    def test_add_rom_checks_the_console_and_never_replaces(self) -> None:
        def add(name: str, system: str) -> dict[str, object]:
            src = self._write(name, b"data", root=self.base / "local")
            with mock.patch.object(roms, "send_file_to_handheld", return_value={"ok": True}) as send:
                roms.add_rom(self.tx, local_path=src, system=system)
            return dict(send.call_args.kwargs)

        sent = add("Game.sfc", "snes")
        self.assertEqual((sent["root_id"], sent["rel_dir"]), ("emulation_roms", "snes"))
        self.assertFalse(sent.get("overwrite", False))
        self.assertEqual(add("Rally (Track 1).bin", "psx")["rel_dir"], "psx")
        self.assertEqual(add("scph5501.bin", "bios")["root_id"], "emulation_bios")
        self.assertEqual(add("dc_boot.bin", "bios")["rel_dir"], "dc")
        src = self._write("Game.sfc", b"data", root=self.base / "local")
        taken = SafetyViolationError("File 'Game.sfc' already exists in 'emulation_roms'. Pass overwrite=True to replace it.")
        with mock.patch.object(roms, "send_file_to_handheld", side_effect=taken), self.assertRaisesRegex(
            SafetyViolationError, "already on the handheld"
        ):
            roms.add_rom(self.tx, local_path=src, system="snes")
        for name, system in (
            ("a.docx", "snes"), ("Rally.bin", "snes"), ("a.exe", "bios"), ("a.sfc", "nosuch"), ("a.sfc", "..\\snes"), ("a.sfc", ""),
        ):
            with self.subTest(name=name, system=system), self.assertRaises((SafetyViolationError, ValueError)):
                add(name, system)


class TestEmulationConsole(_IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()
        server, self.state = create_server(port=0, demo=True, cfg=CompanionConfig())
        running = _serving(server)
        running.__enter__()
        self.addCleanup(running.__exit__, None, None, None)

    def _upload(self, name: str, system: str, *, token: str | None = None) -> tuple[int, dict[str, object]]:
        conn = http.client.HTTPConnection("127.0.0.1", self.state.port, timeout=60)
        try:
            conn.request("POST", "/api/emulation/add-game", body=b"rom", headers={
                "X-Ally-Token": self.state.token if token is None else token,
                "X-File-Name": urllib.parse.quote(name), "X-System": system,
                "Origin": f"http://127.0.0.1:{self.state.port}",
            })
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            conn.close()

    def _staged(self) -> list[Path]:
        return list(self.state.get_staging_root().glob("rom_*"))

    def test_upload_runs_as_a_job_and_leaves_no_copy_behind(self) -> None:
        status, out = self._upload("Pokémon 日本.sfc", "snes")
        self.assertEqual(status, 200, out)
        job_id = str(out["job"]["job_id"])  # type: ignore[index]
        deadline = time.time() + 15
        while time.time() < deadline and self.state.job_manager.get(job_id).status not in ("completed", "failed"):
            time.sleep(0.05)
        self.assertEqual(self.state.job_manager.get(job_id).status, "completed")
        self.assertIn("Pokémon 日本.sfc", {r["file"] for r in self.state.demo_roms})
        self.assertEqual(self._staged(), [])

    def test_bad_uploads_are_refused(self) -> None:
        for name, system in (("a.docx", "snes"), ("../a.sfc", "snes"), ("a.sfc", "nosuch")):
            status, _ = self._upload(name, system)
            self.assertEqual(status, 400, (name, system))
        self.assertIn(self._upload("a.sfc", "snes", token="wrong")[0], (401, 403))
        self.assertEqual(self._staged(), [])

    def test_job_that_cannot_start_leaves_no_copy_behind(self) -> None:
        with self.state.lock_manager.acquire("saves.backup", holder="test"):
            status, _ = self._upload("a.sfc", "snes")
        self.assertGreaterEqual(status, 400)
        self.assertEqual(self._staged(), [])

    def test_emudeck_can_be_opened_on_the_handheld(self) -> None:
        self.assertEqual(_console_post(self.state, "/api/streaming/launch", {"app_id": "emudeck"})[0], 200)


class TestEmuDeckGuide(unittest.TestCase):
    def test_guide_is_in_the_app_and_links_only_to_emudeck(self) -> None:
        steps = render_emudeck_steps("x")
        self.assertIn("https://www.emudeck.com/", steps)
        self.assertEqual(steps.count("href="), 1)
        page = render_console_html("t", csp_nonce="n")
        self.assertNotIn("__EMU_", page)
        for label in ("Add Games", "System Files", "Change Folder", "Refresh"):
            self.assertIn(label, steps)
            self.assertIn(label, page)


@unittest.skipUnless(shutil.which("node"), "needs Node")
class PageBehaviorTests(unittest.TestCase):
    def _cards(self, detected: dict[str, bool]) -> str:
        page = render_console_html("t")
        start = page.index("  const streamCards = [")
        js = page[start:page.index('}).join("");', start) + len('}).join("");')]
        js = f"const detected = {json.dumps(detected)}, esc = String, grid = {{}}, document = {{getElementById: () => grid}};{js}console.log(grid.innerHTML);"
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout

    def test_an_app_that_is_missing_can_always_be_installed(self) -> None:
        # The setup card, which also has these buttons, goes away once any streaming app is there.
        for have, action in (("chiaki_ng", "install_moonlight"), ("moonlight", "install_chiaki")):
            shown = self._cards({have: True})
            self.assertEqual(re.findall(r'data-cap-action="(\w+)"', shown), [action])
            self.assertIn(f'data-launch-app="{have}"', shown)
        self.assertNotIn("data-cap-action", self._cards({"moonlight": True, "chiaki_ng": True}))

    def test_a_power_setting_that_is_on_offers_nothing_to_turn_on(self) -> None:
        page = render_console_html("t")
        start = page.index("  const renderPresetRow = ")
        js = page[start:page.index("  const entries = ", start)]
        rule = page.index("const presetIsOn = ")
        js = f"""{page[rule:page.index("function openWizard", rule)]}
const esc = String, meta = {{title: "T", summary: "S"}}, data = {{}}; let nothingRead = false; const nothingReadYet = () => nothingRead;
const row = (id, pCur) => {{ {js} return renderPresetRow([id, meta]); }};
console.log(JSON.stringify([["hibernate_on_power_button", "all_schemes_hibernate", true], ["bag_safe_wake_guard", "bag_safe_wake_guard_enabled", true],
  ["disable_fast_startup", "fast_startup_enabled", false]].map(([id, key, on]) => [on, !on].map((v) => {{
    const html = row(id, {{[key]: v}}); return [html.includes(">On<"), html.includes(">Turn On<")]; }}))));
nothingRead = true; console.log(row("hibernate_on_power_button", {{}}));"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        shown, _, unread = out.stdout.partition("\n")
        self.assertEqual(json.loads(shown or "null"), [[[True, False], [False, True]]] * 3, out.stderr)
        # Before the handheld has been read, nobody knows whether it is on or off.
        self.assertNotIn(">Off<", unread)
        self.assertNotIn(">Turn On<", unread)

    def test_every_question_has_a_button_that_says_what_it_does(self) -> None:
        page = render_console_html("t")
        calls = [page[m.start():m.start() + 200] for m in re.finditer(r"(?<!function )openConfirm\(", page)]
        self.assertGreater(len(calls), 15)
        for call in calls:
            action = re.match(r"openConfirm\(\s*(?:`(?:[^`]*)`|\"[^\"]*\"), \"([^\"]+)\", ?", call)
            self.assertTrue(action and action[1] not in ("Confirm", "OK", "Yes") and len(action[1]) < 16, call[:120])

    def test_opening_an_app_is_said_in_plain_words(self) -> None:
        page = render_console_html("t")
        self.assertNotIn("Windows Session 1", page)
        self.assertIn("is opening on the handheld.", page)


if __name__ == "__main__":
    unittest.main()
