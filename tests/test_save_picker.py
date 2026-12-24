"""Choosing which saves to back up, and saying which ones Steam or Xbox already keep online."""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from threading import Thread
from typing import Any
from unittest import mock

from ally_companion.api.server import create_mobile_server
from ally_companion.config import CompanionConfig
from ally_companion.features import save_picker, saves
from ally_companion.features.mods import engines
from ally_companion.features.presets import PRESET_DEFINITIONS
from ally_companion.safety import SafetyViolationError
from ally_companion.web.server import create_server
from ally_companion.web.ui import render_console_html
from tests.test_audit_data_safety import _TempCase
from tests.test_mobile_api import _PinnedMobileClient

HOME = "C:/Users/Player"
STEAM = "C:/Program Files (x86)/Steam"


def _cache(*entries: tuple[str, int, int, int], uploaded: int = 1) -> str:
    rows = "".join(
        f'\t"{key}"\n\t{{\n\t\t"root"\t\t"{root}"\n\t\t"size"\t\t"{size}"\n\t\t"localtime"\t\t"{when}"\n'
        f'\t\t"remotetime"\t\t"{uploaded}"\n\t}}\n'
        for key, root, size, when in entries
    )
    return f'"1"\n{{\n\t"ChangeNumber"\t\t"-5"\n{rows}}}\n'


class LinkTests(unittest.TestCase):
    def test_files_in_onedrive_are_not_taken_for_links(self) -> None:
        code = save_picker._COPY_SNIPPET
        code = code[code.index("def _leads_elsewhere"):code.index("def _hash")]
        space: dict[str, Any] = {"os": mock.Mock(path=mock.Mock(islink=lambda _: False))}
        exec(code, space)  # noqa: S102 - our own text, as it runs on the handheld
        for tag, elsewhere in ((0, False), (0x9000101A, False), (0x9000001A, False), (0xA0000003, True), (0xA000000C, True)):
            space["os"].lstat = lambda _path, tag=tag: mock.Mock(st_reparse_tag=tag)
            self.assertIs(space["_leads_elsewhere"]("C:/a.sav"), elsewhere, hex(tag))


def _list(files: dict[str, list[list[Any]]], steam: dict[str, str] | None = None, **more: Any) -> dict[str, Any]:
    out = save_picker.build_save_list({"files": files, "steam": steam or {}, **more})
    return {g["name"]: g for g in out["games"]}


def _labels(game: dict[str, Any]) -> list[str]:
    return sorted(s["label"] for s in game["saves"])


class SplitSavesTests(unittest.TestCase):
    def test_each_save_a_person_knows_is_its_own_entry(self) -> None:
        farm, cyber = f"{HOME}/AppData/Roaming/StardewValley/Saves", f"{HOME}/Saved Games/CD Projekt Red/Cyberpunk 2077"
        skyrim = f"{HOME}/OneDrive/Documents/My Games/Skyrim Special Edition"
        games = _list({
            "One farm": [[f"{farm}/Oak_1/Oak_1", 9, 1], [f"{farm}/Oak_1/SaveGameInfo", 9, 1]],
            "Cyberpunk": [
                [f"{cyber}/AutoSave-0/sav.dat", 9, 1], [f"{cyber}/ManualSave-2/sav.dat", 9, 1],
                [f"{STEAM}/steamapps/common/Cyberpunk 2077/r6/config/inputs.xml", 9, 1],
            ],
            "Skyrim": [[f"{skyrim}/Saves/Save1_A.ess", 9, 1], [f"{skyrim}/Saves/Save1_A.skse", 9, 1],
                       [f"{skyrim}/Saves/Save2_A.ess", 9, 1], [f"{skyrim}/SkyrimPrefs.ini", 9, 1]],
        })
        self.assertEqual(_labels(games["One farm"]), ["Oak_1"])
        self.assertEqual(_labels(games["Cyberpunk"]), ["AutoSave-0", "ManualSave-2", "Settings and logs"])
        self.assertEqual(_labels(games["Skyrim"]), ["Save1_A", "Save2_A", "Settings and logs"])

    def test_names_made_by_a_machine_are_shortened(self) -> None:
        names = {
            "Save2_1A2B3C4D_1_4F616B_MarkarthVlindrelHall_000008_20200102030405_1_1": "Save2, Markarth Vlindrel Hall",
            "ManualSave_1234a_7e000c00_2e00ac9": "ManualSave",
            "MARTINAISE, DAY 1, 23-55(6_24_2026 10-59-47 PM)": "MARTINAISE, DAY 1, 23-55",
            "Quick Save (Backup)(6_24_2026 11-02-01 PM)": "Quick Save (Backup)",
            "Oak_123456789": "Oak",
            **{same: same for same in ("Oak_311", "data_1_backup20260617", "02_01_2024-1055_0h 1m 57s", "rep_persistentgamedata1",
                                       "SRDR30015", "save_20240101", "Before the end (hard mode)", "(6_24_2026 11-02-01 PM)")},
        }
        for name, shown in names.items():
            path = f"{HOME}/Saved Games/Maker/Saves/{name}.sav"
            [save] = _list({"G": [[path, 9, 1]]})["G"]["saves"]
            self.assertEqual((save["label"], save["file"], save["paths"]), (shown, name.split(".")[0], [path]))
        # A save keeps the id it had before, so choices made earlier still fit.
        folder = f"{HOME}/Saved Games/Maker/Saves"
        [save] = _list({"G": [[f"{folder}/Oak_123456789.sav", 9, 1]]})["G"]["saves"]
        self.assertEqual(save["id"], hashlib.sha256(f"G|{folder}|Oak_123456789".lower().encode()).hexdigest()[:16])
        two = _list({"G": [[f"{folder}/Oak_123456789.sav", 9, 1], [f"{folder}/Oak_987654321.sav", 9, 2]]})["G"]["saves"]
        self.assertEqual(([s["label"] for s in two], len({s["id"] for s in two})), (["Oak", "Oak"], 2))

    def test_an_xbox_save_is_never_split(self) -> None:
        wgs = f"{HOME}/AppData/Local/Packages/Maker.Game_x/SystemAppData/wgs/0009"
        game = _list({"G": [[f"{wgs}/containers.index", 9, 1], [f"{wgs}/A/1", 9, 1], [f"{wgs}/B/2", 9, 1]]})["G"]
        self.assertEqual(_labels(game), ["Xbox save"])
        self.assertEqual(game["cloud"]["state"], "xbox")

    def test_every_file_is_in_exactly_one_save(self) -> None:
        rows = [[f"{HOME}/AppData/Local/G/Saved/{p}", 9, 1] for p in ("Config/a.ini", "SaveGames/s1.sav", "SaveGames/u/s2.sav")]
        game = _list({"G": [*rows, [f"{STEAM}/userdata/7/99/remote/s3.sav", 9, 1]]})["G"]
        self.assertEqual(sorted(p for s in game["saves"] for p in s["paths"]), sorted([*(r[0] for r in rows), f"{STEAM}/userdata/7/99/remote/s3.sav"]))


class CloudStateTests(unittest.TestCase):
    save = f"{HOME}/AppData/LocalLow/Team/Game/user1.dat"

    def _state(self, *entries: tuple[str, int, int, int], uploaded: int = 1, **kw: Any) -> str:
        cache = {f"{STEAM}/userdata/7/42/remotecache.vdf".lower(): _cache(*entries, uploaded=uploaded)}
        rows = kw.get("rows", [[self.save, 100, 5000]])
        return _list({"Game": rows}, cache)["Game"]["cloud"]["state"]

    def test_uploaded_changed_and_missing_saves_are_told_apart(self) -> None:
        self.assertEqual(self._state(("Team/Game/user1.dat", 12, 100, 5000)), "steam")
        self.assertEqual(self._state(("Team/Game/user1.dat", 12, 100, 4000)), "old")
        self.assertEqual(self._state(("Team/Game/user1.dat", 12, 90, 5000)), "old")
        self.assertEqual(self._state(("Team/Game/user1.dat", 12, 100, 5000), uploaded=0), "none")
        self.assertEqual(self._state(), "none")
        two = [[self.save, 100, 5000], [self.save.replace("user1", "user2"), 100, 5000]]
        self.assertEqual(self._state(("Team/Game/user1.dat", 12, 100, 5000), rows=two), "part")

    def test_settings_and_spare_copies_do_not_count_as_missing_saves(self) -> None:
        rows = [[self.save, 100, 5000], [self.save + ".bak1", 100, 1], [f"{HOME}/AppData/LocalLow/Team/Game/Player.log", 5, 9]]
        self.assertEqual(self._state(("Team/Game/user1.dat", 12, 100, 5000), rows=rows), "steam")

    def test_a_slot_that_was_not_uploaded_is_noticed(self) -> None:
        # Every slot holds a file with the same name, so the name alone says nothing.
        slots = [[self.save.replace("user1.dat", f"Slot{n}/sav.dat"), 100, 5000 + 60 * n] for n in (1, 2)]
        up = ("Team/Game/Slot1/sav.dat", 12, 100, 5060)
        self.assertEqual(self._state(up, rows=slots), "part")
        copy = [slots[0], [f"{STEAM}/userdata/7/42/local/sav.dat", 100, 5060]]
        self.assertEqual(self._state(up, rows=copy), "steam")

    def test_another_games_cloud_copy_is_not_credited(self) -> None:
        # Steam stores bare names for its own per-game folder, and many games use the same ones.
        mine = [[f"{STEAM}/userdata/7/99/remote/system.bin", 100, 5000]]
        self.assertEqual(self._state(("system.bin", 0, 100, 5000), rows=mine), "none")
        self.assertEqual(self._state(("system.bin", 1, 100, 5000), rows=mine), "none")
        yours = [[f"{STEAM}/userdata/7/42/remote/system.bin", 100, 5000]]
        self.assertEqual(self._state(("system.bin", 0, 100, 5000), rows=yours), "steam")


@unittest.skipIf(os.name == "nt", "uses a POSIX stand-in for ludusavi.exe")
class BackUpChosenTests(_TempCase):
    def setUp(self) -> None:
        super().setUp()
        patcher = mock.patch.object(save_picker, "discover_environment", side_effect=saves.discover_environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.game_dir = self.profile / "AppData" / "LocalLow" / "Team" / "Game"
        self.game_dir.mkdir(parents=True)
        for name in ("slot1.sav", "slot2.sav", "huge.pak"):
            (self.game_dir / name).write_text(name, encoding="utf-8")
        self.calls = self.root / "calls.txt"
        exe = self.root / "bin" / "ludusavi"
        exe.parent.mkdir()
        files = {str(self.game_dir / n): {"bytes": 9} for n in ("slot1.sav", "slot2.sav")}
        exe.write_text(
            f"#!{sys.executable}\nimport json, sys\n"
            f"games = {{'Game': {{'files': {files!r}}}, 'Other': {{'files': {{}}, 'registry': {{'K': {{}}}}}}}}\n"
            f"open({str(self.calls)!r}, 'a').write(json.dumps(sys.argv[1:]) + '\\n')\n"
            "names = sys.argv[sys.argv.index('--') + 1:] if '--' in sys.argv else list(games)\n"  # as the real one
            "print(json.dumps({'games': {n: games[n] for n in names}}))\n",
            encoding="utf-8",
        )
        exe.chmod(0o755)
        self.dev = self.tx(extra_env={"PATH": f"{exe.parent}:/usr/bin:/bin"})
        self.scan = save_picker.find_saves(self.dev)

    def _backup_calls(self) -> list[list[str]]:
        rows = [json.loads(x) for x in self.calls.read_text(encoding="utf-8").splitlines()]
        return [r for r in rows if "--preview" not in r]

    def test_finding_saves_writes_nothing(self) -> None:
        self.assertEqual([g["name"] for g in self.scan["games"]], ["Game", "Other"])
        self.assertEqual(self._backup_calls(), [])
        self.assertFalse(self.backup.exists())
        self.assertNotIn(str(self.game_dir), json.dumps([s.get("paths") for g in save_picker.for_display(self.scan)["games"] for s in g["saves"]]))

    def test_only_the_chosen_game_is_named(self) -> None:
        out = save_picker.back_up_chosen(self.dev, self.scan, games=["Game"])
        self.assertTrue(out["ok"], out)
        self.assertEqual([c[c.index("--") + 1:] for c in self._backup_calls()], [["Game"]])

    def test_choosing_no_pc_game_never_backs_up_all_of_them(self) -> None:
        srm = self.emulation / "saves" / "retroarch" / "a.srm"
        srm.parent.mkdir(parents=True)
        srm.write_text("x", encoding="utf-8")
        scan = save_picker.find_saves(self.dev)
        self.assertTrue(save_picker.back_up_chosen(self.dev, scan, games=[save_picker.EMULATOR_ENTRY])["ok"])
        self.assertEqual(self._backup_calls(), [])
        with self.assertRaisesRegex(SafetyViolationError, "at least one"):
            save_picker.back_up_chosen(self.dev, scan, games=[])

    def test_the_phone_leaves_out_the_unticked_games(self) -> None:
        with mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.root / "cfg")}):
            cfg = CompanionConfig(mode="remote_ssh", host="handheld", data_root=str(self.backup))
            server, state = create_mobile_server(
                bind_host="127.0.0.1", port=0, role="bridge", cfg=cfg, tls_dir=self.root / "tls",
                devices_path=self.root / "devices.json", bridge_staging_dir=self.root / "staging",
                transport_override=self.dev,
            )
            Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            pin = state.tls_identity.spki_sha256_b64url
            pairing = state.pairing_manager.start_pairing(
                spki_sha256_b64url=pin, endpoints=[f"https://127.0.0.1:{state.port}"]
            )
            phone = _PinnedMobileClient(state.port, pin)
            phone.pair(pairing.pairing_token)

            def backup(**more: Any) -> Any:
                code, out = phone.request_json("POST", "/api/v1/saves/backup", more)
                self.assertIn(code, (200, 202), out)
                if more["dry_run"]:
                    return out["detected_games"], out["left_out_games"], out["total_files"]
                for _ in range(200):
                    job = phone.request_json("GET", f"/api/v1/jobs/{out['job_id']}")[1]
                    if job["status"] not in ("queued", "running"):
                        return job
                    time.sleep(0.05)
                self.fail(job)

            self.assertEqual(backup(dry_run=True), (["Game", "Other"], [], 2))

            save_picker.store_scan(cfg, {"games": []}, ["Other"])
            self.assertEqual(backup(dry_run=True), (["Game"], ["Other"], 2))
            previews = len(self.calls.read_text(encoding="utf-8").splitlines())
            job = backup(dry_run=False)
            self.assertEqual((job["status"], job["result"]["ok"], job["result"]["games_saved"]), ("completed", True, 1), job)
            self.assertEqual([c[c.index("--") + 1:] for c in self._backup_calls()], [["Game"]])
            # The list from the preview is used again, so the person does not wait for it twice.
            self.assertEqual(len(self.calls.read_text(encoding="utf-8").splitlines()), previews + 1)

            save_picker.store_scan(cfg, {"games": []}, ["Game", "Other"])
            self.assertEqual(backup(dry_run=True)[:2], ([], ["Game", "Other"]))
            job = backup(dry_run=False)
            self.assertEqual(job["status"], "failed", job)
            self.assertIn("Every game is unticked", job["error"])
            self.assertEqual(len(self._backup_calls()), 1)

            # Both games are new since this choice was made, so both are backed up.
            save_picker.store_scan(cfg, {"games": []}, ["Long Gone"])
            self.assertEqual(backup(dry_run=False)["result"]["games_saved"], 2)

    def test_a_name_or_save_that_was_not_listed_is_refused(self) -> None:
        for games, parts in ((["../etc"], None), ([], {"Game": ["0" * 16]}), ([], {"Nope": ["x"]})):
            with self.assertRaises(SafetyViolationError):
                save_picker.back_up_chosen(self.dev, self.scan, games=games, parts=parts)
        self.assertEqual(self._backup_calls(), [])

    def test_one_save_is_backed_up_and_restored_without_touching_the_rest(self) -> None:
        slot1 = next(s for s in self.scan["games"][0]["saves"] if s["label"] == "slot1")
        out = save_picker.back_up_chosen(self.dev, self.scan, games=[], parts={"Game": [slot1["id"]]})
        self.assertTrue(out["ok"], out)
        self.assertEqual(self._backup_calls(), [])
        folder = next((self.backup / "Saves").glob("ChosenSaves_*"))
        self.assertEqual([p.name for p in folder.rglob("*.sav")], ["slot1.sav"])
        listed = saves.list_save_snapshots(self.dev)["snapshots"][0]
        self.assertEqual((listed["kind"], listed["games"], listed["file_count"]), ("chosen_saves", ["Game"], 1))

        for name in ("slot1.sav", "slot2.sav"):
            (self.game_dir / name).write_text("newer", encoding="utf-8")
        done = saves.preview_or_restore_save_snapshot(self.dev, snapshot_id=folder.name, dry_run=False)
        self.assertEqual((self.game_dir / "slot1.sav").read_text(encoding="utf-8"), "slot1.sav")
        self.assertEqual((self.game_dir / "slot2.sav").read_text(encoding="utf-8"), "newer")
        # The safety copy holds just the replaced file. The folder could be a whole game of many gigabytes.
        kept = Path(done["pre_restore_dir"])
        self.assertEqual([p.name for p in kept.rglob("*") if p.is_file() and p.suffix != ".json"], ["slot1.sav"])
        saves.preview_or_restore_save_snapshot(self.dev, snapshot_id=done["pre_restore_snapshot_id"], dry_run=False)
        self.assertEqual((self.game_dir / "slot1.sav").read_text(encoding="utf-8"), "newer")


@unittest.skipIf(os.name == "nt", "the handheld paths here are POSIX")
class RestoreOneGameTests(_TempCase):
    def test_only_the_named_folder_of_a_backup_comes_back(self) -> None:
        dirs = {n: self.profile / "Saved Games" / n for n in ("Hades", "Bastion")}
        for path in dirs.values():
            path.mkdir(parents=True)
            (path / "a.sav").write_text("old", encoding="utf-8")
        made = saves.run_save_backup(
            self.tx(), dry_run=False, force_native=True, extra_save_dirs=[(n, str(p)) for n, p in dirs.items()]
        )
        for path in dirs.values():
            (path / "a.sav").write_text("new", encoding="utf-8")
        snap = made["snapshot_id"]
        with self.assertRaisesRegex(SafetyViolationError, "not in this backup"):
            saves.preview_or_restore_save_snapshot(self.tx(), snapshot_id=snap, dry_run=True, only_games=["Celeste"])
        prev = saves.preview_or_restore_save_snapshot(self.tx(), snapshot_id=snap, dry_run=True, only_games=["Hades"])
        self.assertEqual([t["label"] for t in prev["targets"]], ["Hades"])
        saves.preview_or_restore_save_snapshot(self.tx(), snapshot_id=snap, dry_run=False, only_games=["Hades"])
        self.assertEqual({n: (p / "a.sav").read_text(encoding="utf-8") for n, p in dirs.items()}, {"Hades": "old", "Bastion": "new"})


class GuideWordingTests(unittest.TestCase):
    def test_guides_name_a_button_that_exists(self) -> None:
        root = Path(__file__).resolve().parents[1]
        guides = [*root.glob("portal/templates/mod_guides/*.html"), root / "docs/MOD_MANAGER.md",
                  *root.glob("src/ally_companion/guides/*.py"), root / "src/ally_companion/features/capabilities.py"]
        for path in (p for p in guides if p.is_file()):
            text = path.read_text(encoding="utf-8")
            for gone in ("Preview Save Backup", "Back Up Saves", "Refresh Backups"):
                self.assertNotIn(gone, text, path.name)
        self.assertIn("Find My Saves", (root / "src/ally_companion/web/ui.py").read_text(encoding="utf-8"))


    # Names that belong to Windows, macOS, handheld makers and other sites, so they are not in this app.
    NOT_OURS = frozenset({
        "Windows Desktop", "Settings > Network & internet > Wi-Fi", "Network profile type", "Private network", "Properties",
        "Unblock", "OK", "Extract All...", "Y", "Done", "System Settings > Privacy & Security", "Open Anyway", "Allow", "Yes",
        "Run with PowerShell", "Start", "Terminal (Admin)", "Settings > Apps", "Settings > Apps > Installed apps",
        "Windows protected your PC", "More info", "Run anyway", "IPv4 address", "isn't commonly downloaded", "Show more", "Keep anyway",
        "Xbox button", "System Settings > Privacy & Security > Local Network",
        "Add python.exe to PATH", "Control Mode", "Auto", "Desktop", "Gamepad", "Launch Options", "Manual Download",
        "Mod Manager Download", "Code", "Download ZIP", "SMAPI", "Steamodded", "Mods", "Ally Companion",
        # Names in Sunshine, Moonlight, Greenlight, and on the consoles themselves.
        "Origin Web UI Allowed", "Only localhost (PC)", "UPnP", "PIN", "Xbox", "Enable remote features", "Power options", "Sleep",
        "Profile & system > Settings > Devices & connections > Remote features", "Test remote play", "My Consoles", "xCloud",
        "Settings > System > Remote Play", "Enable Remote Play", "Settings > System > Remote Play > Link Device",
        # Other mod managers, Cyberpunk's launcher and Steam.
        "Vortex", "Purge Mods", "Mod Organizer 2, r2modman and the Thunderstore app", "REDmod", "Enable mods",
        "Add a Non-Steam Game to My Library",
        # In the technical safety page.
        "never", "Preview Before Every Change & Cross-Surface Lock", "Private",
    })
    TECHNICAL = ("SAFETY_AND_SECURITY",)

    def test_the_help_documents_match_the_app(self) -> None:
        root = Path(__file__).resolve().parents[1]
        scripts = [*(root / "launchers").iterdir(), *(root / "setup").glob("*.ps1"), root / "src/ally_companion/pairing_wizard.py",
                   root / "packaging/windows_installer.iss"]
        shown = html.unescape(re.sub(r"<[^>]+>", " ", render_console_html("t"))) + "".join(
            f"{p.name} {p.read_text(encoding='utf-8')}" for p in scripts)
        shown = " ".join(shown.split())
        docs = {n: (root / "docs" / f"{n}.md").read_text(encoding="utf-8")
                for n in ("GETTING_STARTED", "MOD_MANAGER", "TROUBLESHOOTING", "USING_ALLY_COMPANION",
                          "PC_STREAMING", "XBOX_REMOTE_PLAY", "PLAYSTATION_REMOTE_PLAY", *self.TECHNICAL)}
        docs["README"] = (root / "README.md").read_text(encoding="utf-8")
        anchors = {n: {re.sub(r"[^a-z0-9 -]", "", h.lower()).replace(" ", "-") for h in re.findall(r"^#+ (.+)$", t, re.MULTILINE)}
                   for n, t in docs.items()}
        for name, text in docs.items():
            for bold in re.findall(r"\*\*([^*\n]+)\*\*", text):
                clean = bold.strip().rstrip(":,.")
                is_sentence = bold.rstrip().endswith((":", ",", "."))
                if not is_sentence and clean not in self.NOT_OURS:
                    with self.subTest(name, shown=clean):
                        self.assertTrue(clean in shown, "the app does not show this")
            for page, anchor in re.findall(r"\]\((?:docs/)?([A-Z_]*)(?:\.md)?#([^)]+)\)", text):
                self.assertIn(anchor, anchors[page or name], name)
            base = root if name == "README" else root / "docs"
            for link in re.findall(r"\]\(([^)#:]+)[)#]", text):
                self.assertTrue((base / link).exists(), f"{name} links to {link}")
            if name in self.TECHNICAL:
                continue
            self.assertNotRegex(
                text, r"(?i)\b(FOMOD|zip-slip|buildid|HKCU|HKLM|sshd|OpenSSH|SHA-256|bidirectional\w*|parity|stub|listener|playlists?)\b", name)
        phone = (root / "mobile" / "README.md").read_text(encoding="utf-8")
        for name in ("Pair Mobile Phone", "Turn On Phone Pairing", "Startup Apps"):
            self.assertTrue(f"**{name}**" in phone and name in shown, name)
        # Sync Now keeps its copies of save backups here, so removing the app must not cost them silently.
        self.assertRegex(docs["TROUBLESHOOTING"], r"(?s)Your save backups:.*\.ally-companion.*synced")


class LastBackupTests(_TempCase):
    def _last(self) -> dict[str, Any]:
        return saves.list_save_snapshots(self.tx())["last_backups"]

    def _mapping(self, folder: str, *lines: str) -> None:
        path = self.backup / "Saves" / folder / "mapping.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(["---", *lines, ""]), encoding="utf-8")

    def _manifest(self, folder: str, kind: str, day: int, *labels: str, **more: Any) -> None:
        path = self.backup / "Saves" / folder / "snapshot_manifest.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"kind": kind, "created_at": f"2026-12-{day:02}T00:00:00+00:00",
                                    "folders": [{"label": n} for n in labels], **more}), encoding="utf-8")

    def test_no_backups_yet(self) -> None:
        self.assertEqual(self._last(), {})

    def test_the_time_and_name_come_from_inside_a_ludusavi_backup(self) -> None:
        # Copied from what Ludusavi 0.31 writes. The file is new, as after Sync Now, but the backup is not.
        when = ('backups:', '  - name: "."', '    when: "2026-12-03T00:00:00.040268Z"', '    children:',
                '      - name: x', '        when: "2026-12-04T00:00:00.042429400Z"')
        self._mapping("Baldur_s Gate 3", 'name: "Baldur\'s Gate 3"', *when)
        self._mapping("Nier_ Automata", "name: 'Nier: Automata''s'", *when)
        self._mapping("Balatro", "name: Balatro", *when)
        dec4 = {"at": 1796342400, "single_saves": False}
        self.assertEqual(self._last(), {"Baldur's Gate 3": dec4, "Nier: Automata's": dec4, "Balatro": dec4})

    def test_an_incomplete_backup_does_not_count_as_the_whole_game(self) -> None:
        dec1 = 1796083200
        for day, what in enumerate(("skipped_files", "registry_left_out", "links_left_out"), 2):
            self._manifest(f"Auto_{day}", "automatic", day, what, **{what: ["x"]})
            self.assertEqual(self._last()[what], {"at": dec1 + (day - 1) * 86400, "single_saves": True})
            self._manifest(f"Auto_1{day}", "automatic", 1, what)
            self.assertEqual(self._last()[what], {"at": dec1, "single_saves": False})  # an older one that has everything

    def test_single_saves_and_safety_copies_do_not_count_as_the_whole_game(self) -> None:
        self._manifest("NativeFolders_1", "native_folders", 1, "Hades", "EmuDeck Saves (D:/Emulation)")
        self._manifest("NativeFolders_2", "native_folders", 2, "Hades")
        self._manifest("ChosenSaves_5", "chosen_saves", 5, "Hades", "Celeste")
        self._manifest("pre_restore_6", "pre_restore", 6, "Hades", "Bastion")
        dec1 = 1796083200
        self.assertEqual(self._last(), {
            "Hades": {"at": dec1 + 86400, "single_saves": False},
            "Celeste": {"at": dec1 + 4 * 86400, "single_saves": True},
            save_picker.EMULATOR_ENTRY: {"at": dec1, "single_saves": False},
        })


@unittest.skipUnless(shutil.which("node"), "needs Node")
class LastBackupPageTests(unittest.TestCase):
    def _run(self, *names: str, js: str) -> Any:
        page = render_console_html("t")
        parts = [page[page.index(n):page.index("\n}\n", page.index(n)) + 3] for n in names]
        out = subprocess.run(["node", "-"], input="".join(parts) + js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        return json.loads(out.stdout or "null") or self.fail(out.stderr)

    def test_an_old_backup_is_only_a_worry_when_the_saves_changed(self) -> None:
        said = self._run("function lastBackupText", js="""
const fmtAgo = () => "2 hours ago"; const at = 1000; const b = {at, single_saves: false};
console.log(JSON.stringify([[{modified: 5}, undefined], [{modified: 1001}, b], [{modified: 1003}, b], [{modified: 0}, b],
  [{modified: 5}, {at, single_saves: true}]].map(([g, l]) => lastBackupText(g, l))));""")
        self.assertEqual(said, [
            "Not backed up yet", "Backed up 2 hours ago, no newer changes found", "Changed since the last backup (2 hours ago)",
            "Backed up 2 hours ago", "Only some of its saves backed up (2 hours ago)",
        ])

    def test_ticks_made_while_a_search_runs_are_kept(self) -> None:
        html = render_console_html("t")
        at = html.index("function useSaveScan(")
        js = """
let saveScan = null; const savePick = new Set(), savePartPick = new Map(), renderSaveList = () => {};
""" + html[at:html.index("\n}\n", at) + 3] + """
const game = (name, selected, ...ids) => ({name, selected, saves: ids.map((id) => ({id}))});
useSaveScan({games: [game("Hades", true), game("Celeste", false), game("Doom", true, "a", "b"), game("Gris", false), game("Gone", true)]});
savePick.delete("Hades"); savePick.add("Celeste"); savePick.delete("Doom"); savePartPick.set("Doom", new Set(["b", "old"])); savePick.delete("Gone");
useSaveScan({games: [game("Hades", true), game("Celeste", false), game("Doom", true, "a", "b"), game("Gris", true), game("New", true)]});
console.log(JSON.stringify([[...savePick].sort(), [...savePartPick].map(([n, ids]) => [n, [...ids]])]));"""
        run = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(run.stdout or "null"), [["Celeste", "Gris", "New"], [["Doom", ["b"]]]], run.stderr)

    def test_choosing_another_handheld_drops_the_first_ones_saves(self) -> None:
        said = self._run("function openSavesPage", "function forgetSaves", "function loadSaveList", js="""
const waiting = (text) => text;
const els = {}; const document = {getElementById: (id) => els[id] ||= {hidden: false}};
const SAVE_INTRO = "start"; const savePick = new Set(["Hades"]); const savePartPick = new Map();
let savesOf = 0, saveScan = null, lastBackups = {Hades: {}}, saveListLoading = null, asked = 0;
const loadAuto = () => {}; let auto = null, autoAsked = 0;
const updateSaveButtons = () => {}, loadSnapshots = () => { asked += 1; }, showBanner = () => {};
const useSaveScan = (s) => { saveScan = s; }; const answers = [];
const api = () => new Promise((resolve) => answers.push(resolve));
(async () => {
  openSavesPage(); forgetSaves(); await null; await null;
  answers[1]({scan: "second"}); await new Promise(setImmediate);
  answers[0]({scan: "first"}); await new Promise(setImmediate);
  console.log(JSON.stringify([saveScan, lastBackups, savePick.size, asked, saveListLoading, els.saveIntro.textContent]));
})();""")
        self.assertEqual(said, ["second", None, 0, 2, None, "start"])
        page = render_console_html("t")
        reset = page[page.index("function resetActiveDeviceSubcaches"):]
        self.assertIn("forgetSaves();", reset[:reset.index("\n}\n")])


    def test_only_the_back_up_button_starts_a_backup(self) -> None:
        page = render_console_html("t")
        for button in ("wizBackupNowBtn", "travelBackupSavesBtn"):
            handler = page[page.index(f'getElementById("{button}").addEventListener'):]
            self.assertIn("chooseSavesToBackUp();", handler[:handler.index("\n});")])
        self.assertNotIn('getElementById("backupSavesBtn").click()', page)
        # What ran: nothing but the page when a list is there; the search when there is none.
        said = self._run("async function chooseSavesToBackUp", js="""
let saveJobId = null, saveScan, did, stored; const switchTab = (t) => did.push(t), getCapState = () => ready;
let ready = "ready"; const loadSaveList = async () => { did.push("read"); saveScan = stored; };
const findMySaves = async () => { did.push("find"); }, backUpChosenSaves = () => did.push("BACKUP");
(async () => { const all = [];
  for (const [now, kept, cap] of [["list", null, "ready"], [null, "list", "ready"], [null, null, "ready"], [null, null, "needs_setup"]]) {
    did = []; saveScan = now; stored = kept; ready = cap; await chooseSavesToBackUp(); all.push(did); }
  console.log(JSON.stringify(all)); })();""")
        self.assertEqual(said, [["saves"], ["saves", "read"], ["saves", "read", "find"], ["saves"]])


class SavePickerServerTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict("os.environ", {"ALLY_COMPANION_CONFIG_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)

    def _serve(self, **kw: Any) -> Any:
        server, state = create_server(port=0, **kw)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def call(path: str, body: Any = None) -> tuple[int, dict[str, Any]]:
            data = None if body is None else json.dumps(body).encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{server.server_address[1]}{path}", data=data,
                headers={"X-Ally-Token": state.token, "Content-Type": "application/json"},
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as res:
                    return res.status, json.loads(res.read())
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read())

        return call, state

    def _finish(self, state: Any, job_id: str) -> dict[str, Any]:
        for _ in range(200):
            job = state.job_manager.get(job_id).to_dict()
            if job["status"] not in ("queued", "running"):
                return job
            time.sleep(0.05)
        self.fail("the job did not end")

    def test_a_file_without_a_mod_is_pointed_out(self) -> None:
        note = engines.missing_mod_note
        self.assertIn("no SMAPI mod in it", note(["readme.txt"], "smapi"))
        self.assertEqual(note(["Mod\\Manifest.json", "Mod/a.dll"], "smapi"), "")
        self.assertEqual(note(["readme.txt"], "generic"), "")
        page = render_console_html("t")
        ask = page[page.index("function reviewStagedMod"):]
        self.assertIn("staged.warning", ask[:ask.index("/api/mods/install-staged")])

    def test_preview_mode_never_claims_a_change_on_a_handheld(self) -> None:
        call, _state = self._serve(demo=True)
        self.assertTrue(call("/api/setup/deploy-handheld-app", {})[1]["preview"])
        asked = call("/api/presets/apply", {"preset_id": "bag_safe_wake_guard", "dry_run": True})[1]
        self.assertIn(PRESET_DEFINITIONS["bag_safe_wake_guard"]["summary"], asked["summary"])
        archive = call("/api/storage/archive", {"appid": "1", "archive_drive": "D", "dry_run": True})[1]
        self.assertTrue(any("Hides the game from Steam" in step for step in archive["safety_steps"]))
        # It used to open a connection to the address that was typed.
        with mock.patch("ally_companion.features.capabilities._probe_sunshine_tcp", side_effect=AssertionError("looked")):
            looked = call("/api/capabilities/setup", {
                "capability_id": "streaming", "action_id": "probe_sunshine_host", "params": {"host": "192.0.2.7"},
            })
        self.assertIn("Preview Mode does not look", looked[1]["message"])
        done = call("/api/presets/apply", {"preset_id": "bag_safe_wake_guard", "dry_run": False})[1]
        self.assertEqual(done["output"], "Preview Mode: no setting was changed.")
        listed = call("/api/saves/snapshots")[1]["snapshots"][0]
        offered = call("/api/saves/restore", {"snapshot_id": listed["snapshot_id"], "dry_run": True})[1]["targets"]
        self.assertEqual({t["label"] for t in offered}, set(listed["games"]))

    def test_preview_mode_has_leftovers_to_delete(self) -> None:
        call, _state = self._serve(demo=True)
        found = call("/api/storage/clean-caches", {"dry_run": True})[1]
        self.assertEqual({it["kind"] for it in found["items"]}, {"orphaned_steam_shadercache", "expired_staging"})
        done = call("/api/storage/clean-caches", {"dry_run": False, "paths": [it["path"] for it in found["items"]]})[1]
        self.assertEqual((done["removed_count"], done["freed_bytes"]), (len(found["items"]), found["reclaimable_bytes"]))
        self.assertEqual(call("/api/storage/clean-caches", {"dry_run": True})[1]["items"], [])

    def test_preview_mode_remembers_what_was_left_out(self) -> None:
        call, state = self._serve(demo=True)
        games = call("/api/saves/list")[1]["scan"]["games"]
        self.assertEqual({g["cloud"]["state"] for g in games}, {"steam", "xbox", "old", "part", "none"})
        code, out = call("/api/saves/backup-chosen", {"games": ["Stardew Valley", "Hades"], "parts": {}})
        self.assertEqual(code, 200, out)
        job = self._finish(state, out["job"]["job_id"])
        self.assertEqual((job["status"], job["result"]["games_saved"]), ("completed", 2))
        left = {g["name"] for g in call("/api/saves/list")[1]["scan"]["games"] if not g["selected"]}
        self.assertEqual(left, {g["name"] for g in games} - {"Stardew Valley", "Hades"})

    def test_preview_mode_shows_a_new_backup(self) -> None:
        call, state = self._serve(demo=True)
        self.assertEqual(set(call("/api/saves/snapshots")[1]["last_backups"]), {"Hades", "Stardew Valley"})
        job = call("/api/saves/backup-chosen", {"games": ["Balatro"], "parts": {"Cyberpunk 2077": ["x"], "Hades": ["x"]}})[1]["job"]
        self._finish(state, job["job_id"])
        last = call("/api/saves/snapshots")[1]["last_backups"]
        self.assertEqual({n: b["single_saves"] for n, b in last.items()},
                         {"Balatro": False, "Cyberpunk 2077": True, "Hades": False, "Stardew Valley": False})

    def test_the_list_is_kept_for_the_next_visit(self) -> None:
        cfg = CompanionConfig(mode="remote_ssh", host="ally")
        scan = save_picker.build_save_list({"files": {"Hades": [[f"{HOME}/Saved Games/Hades/p.sav", 9, 1]]}})
        call, state = self._serve(demo=False, cfg=cfg)
        self.assertIsNone(call("/api/saves/list")[1]["scan"])
        with mock.patch("ally_companion.web.server.find_saves", return_value=scan), mock.patch.object(
            type(state), "make_transport", return_value=mock.Mock()
        ):
            job = self._finish(state, call("/api/saves/find", {})[1]["job"]["job_id"])
        self.assertEqual(job["status"], "completed", job)
        shown = call("/api/saves/list")[1]["scan"]["games"][0]
        self.assertTrue(shown["selected"])
        self.assertNotIn("paths", shown["saves"][0])

    def test_a_malformed_choice_is_refused(self) -> None:
        call, _state = self._serve(demo=True)
        for body in ({"games": "Hades"}, {"games": [], "parts": []}, {"games": [], "parts": {"Hades": "x"}}, {"games": []}):
            self.assertGreaterEqual(call("/api/saves/backup-chosen", body)[0], 400, body)


if __name__ == "__main__":
    unittest.main()
