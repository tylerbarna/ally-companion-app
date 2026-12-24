"""Finding and installing mods from the phone app."""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from ally_companion.api import handlers
from ally_companion.api.server import create_mobile_server
from ally_companion.config import CompanionConfig
from ally_companion.features.mods import search, sources
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from tests.test_mobile_api import _PinnedMobileClient
from tests.test_thunderstore_install import _Thunderstore
from tests.test_wave3_mods_ecosystem import _TempHandheldTransport

CRYPTID = "https://thunderstore.io/package/download/spectralpack/Cryptid/"


class PhoneAgreesWithThePagesTests(unittest.TestCase):
    """The phone server words some answers itself; they must say the same as the pages on the computer."""

    def test_a_large_drive_with_plenty_of_room_is_not_low_on_space(self) -> None:
        for free_gib, status in ((169, "healthy"), (20, "low_space")):
            drive = {"letter": "C", "fs": "NTFS", "free_bytes": free_gib << 30, "total_bytes": 1906 << 30}
            out = handlers._enrich_doctor_for_mobile_contract({"environment": {"volumes": [drive]}}, [], generated_at="")
            self.assertEqual(out["storage_health"][0]["status"], status)

    def test_an_xbox_game_on_ntfs_is_not_blamed_on_the_drive(self) -> None:
        inv = {"volumes": [{"letter": "C", "fs": "NTFS"}], "games": [{"store": "xbox", "id": "x", "name": "Pentiment", "drive": "C"}]}
        reason = handlers._normalize_games_for_mobile_contract(inv)["games"][0]["lock_reason"]
        self.assertIn("Xbox app", reason)
        self.assertNotIn("NTFS", reason)


class PhoneModTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.game = self.root / "Balatro"
        self.game.mkdir()
        self.mods = self.root / "Roaming" / "Balatro" / "Mods"
        self.site = _Thunderstore()
        self.row = {"id": "2379780", "store": "steam", "name": "Balatro", "install_dir": str(self.game), "adapter": "balatro"}
        for patch in (
            mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.root / "cfg")}),
            mock.patch.object(sources.urllib.request, "urlopen", self.site),
            mock.patch.object(
                handlers, "discover_moddable_games", side_effect=lambda *_a, **_k: {"active": [self.row], "excluded": []}
            ),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        server, self.state = create_mobile_server(
            port=0,
            role="bridge",
            cfg=CompanionConfig(mode="remote_ssh", host="handheld", data_root=str(self.root / "data")),
            tls_dir=self.root / "tls",
            devices_path=self.root / "devices.json",
            bridge_staging_dir=self.root / "staging",
            transport_override=_TempHandheldTransport(extra_env={"APPDATA": str(self.root / "Roaming")}),
        )
        threading.Thread(target=server.serve_forever, daemon=True).start()
        for stop in (server.server_close, server.shutdown):
            self.addCleanup(stop)
        pin = self.state.tls_identity.spki_sha256_b64url
        session = self.state.pairing_manager.start_pairing(
            spki_sha256_b64url=pin, endpoints=[f"https://127.0.0.1:{self.state.port}"]
        )
        self.phone = _PinnedMobileClient(self.state.port, pin)
        self.phone.pair(session.pairing_token)

    def _install(self, *, dry_run: bool, url: str = CRYPTID):
        return self.phone.request_json(
            "POST",
            "/api/v1/mods/games/2379780/install",
            {"source": {"type": "catalog", "url": url}, "dry_run": dry_run},
            confirmed=not dry_run,
        )

    def _finished(self, job_id: str):
        for _ in range(300):
            job = self.state.job_manager.get(job_id)
            if job.status in ("completed", "failed", "cancelled"):
                return job
            time.sleep(0.05)
        self.fail("the job did not finish")

    def test_a_mod_brings_what_it_needs_and_keeps_its_name(self) -> None:
        status, preview = self._install(dry_run=True)
        self.assertEqual(status, 200, preview)
        self.assertEqual(preview["archive_name"], "Cryptid and 3 it needs")
        self.assertEqual(preview["also_adds"], ["lovely", "Steamodded", "Amulet"])
        self.assertGreater(preview["file_count"], 8)
        self.assertFalse(preview["will_overwrite"])
        self.assertFalse(self.mods.exists())
        self.assertEqual(list(self.game.iterdir()), [])

        fetched = list(self.site.downloaded)
        status, answer = self._install(dry_run=False)
        self.assertEqual(status, 202, answer)
        job = self._finished(answer["job_id"])
        self.assertEqual(job.status, "completed", job.error)
        self.assertEqual(self.site.downloaded, fetched)  # the files from the preview are used
        self.assertTrue((self.game / "winmm.dll").is_file())
        folders = sorted(p.name for p in self.mods.iterdir() if p.is_dir() and not p.name.startswith("."))
        # Before, a folder was named after the version, like 0.5.12.
        self.assertEqual(folders, ["Steamodded-Steamodded", "just_frostice482-Amulet", "spectralpack-Cryptid"])
        self.assertEqual(list((self.root / "staging").rglob("*.zip")), [])

    def test_saves_are_backed_up_first_and_no_mod_changes_when_that_fails(self) -> None:
        """The phone cannot ask what to do then, so it says where to go on."""
        asked: list[str] = []

        def refuse(_tx: object, game: str, **_more: object) -> None:
            asked.append(game)
            raise SafetyViolationError("No saves were found.")

        self.mods.mkdir(parents=True)
        (self.mods / "Map").mkdir()
        (self.mods / "Map" / "main.lua").write_text("x")
        before = sorted(p.name for p in self.root.rglob("*") if "Mods" in p.parts)
        listed = {"backups": [{"backup_id": "b1", "game_name": "Balatro"}]}
        with (
            mock.patch.object(handlers.auto_runs, "before_mods", refuse),
            mock.patch.object(handlers, "list_mod_backups", return_value=listed),
            mock.patch.object(handlers, "toggle_or_remove_mod_via_transport") as change,
            mock.patch.object(handlers, "rollback_mod_backup_via_transport") as undo,
        ):
            base = "/api/v1/mods/games/2379780"
            for path, body in (
                (f"{base}/toggle", {"mod_name": "Map", "action": "disable"}), (f"{base}/remove", {"mod_name": "Map", "dry_run": False}),
                ("/api/v1/mods/backups/b1/rollback", {"dry_run": False}),
            ):
                with self.subTest(path=path):
                    status, answer = self.phone.request_json("POST", path, body, confirmed=True)
                    self.assertGreaterEqual(status, 400)
                    self.assertIn("On the computer you can go on", str(answer))
            change.assert_not_called()
            undo.assert_not_called()
            job = self._finished(self._install(dry_run=False)[1]["job_id"])
            self.assertEqual(job.status, "failed")
            self.assertIn("No mod was changed", str(job.error))
        self.assertEqual(asked, ["Balatro"] * 4)
        self.assertEqual(sorted(p.name for p in self.root.rglob("*") if "Mods" in p.parts), before)

    def test_power_settings_that_cannot_be_read_are_not_shown_as_on_or_off(self) -> None:
        with mock.patch.object(_TempHandheldTransport, "run_powershell", return_value=CommandResult(1, "", "timed out")):
            status, answer = self.phone.request_json("GET", "/api/v1/presets")
        # An error here would make the phone show the whole handheld as asleep.
        self.assertEqual((status, answer["presets"]), (200, []))

    def test_smapi_can_be_added_and_the_step_in_steam_is_named(self) -> None:
        self.row.update(id="2379780", name="Stardew Valley", adapter="smapi")
        (self.game / "Stardew Valley.deps.json").write_text("{}", encoding="utf-8")
        with (
            mock.patch.object(search, "search_thunderstore_mods", return_value=[]),
            mock.patch.object(search, "search_nexus_mods", return_value=[]),
        ):
            found = self.phone.request_json("GET", "/api/v1/mods/catalog?game_id=2379780&live=1&nexus=1")[1]["items"]
        self.assertEqual([(m["name"], m["source"]) for m in found], [("SMAPI (Stardew Modding API)", "github")])
        self.assertIn("Steam needs one line", found[0]["summary"])
        status, preview = self._install(dry_run=True, url=found[0]["download_url"])
        self.assertEqual((status, preview["archive_name"], preview["also_adds"]), (200, "SMAPI", []), preview)
        self.assertFalse((self.game / "StardewModdingAPI.exe").exists())
        job = self._finished(self._install(dry_run=False, url=found[0]["download_url"])[1]["job_id"])
        self.assertEqual(job.status, "completed", job.error)
        self.assertTrue((self.game / "StardewModdingAPI.exe").is_file())

    def test_a_failure_part_way_says_what_was_added(self) -> None:
        real = handlers.install_mod_via_transport

        def install(tx, archive, **kw):
            if "Amulet" in archive.name and not kw["dry_run"]:
                raise RuntimeError("the card is full.")
            return real(tx, archive, **kw)

        with mock.patch.object(handlers, "install_mod_via_transport", install):
            job = self._finished(self._install(dry_run=False)[1]["job_id"])
        self.assertEqual(job.status, "failed")
        self.assertIn("Amulet could not be added", str(job.error))
        self.assertIn("lovely, Steamodded", str(job.error))
        self.assertFalse((self.mods / "spectralpack-Cryptid").exists())

    def test_a_game_the_app_does_not_know_is_refused(self) -> None:
        self.row["adapter"] = "generic"
        status, answer = self._install(dry_run=True)
        self.assertEqual(status, 400, answer)
        self.assertIn("Open the mod's page", answer["error"]["message"])
        self.assertEqual(self.site.downloaded, [])

    def test_search_is_for_the_chosen_game(self) -> None:
        self.row.update(id="1092790", name="Inscryption", adapter="bepinex")
        asked = []

        def thunderstore(game, query, *, page=""):
            asked.append((game, query, page))
            return [{"source": "thunderstore", "package": "a_b-My_Mod", "name": "My Mod", "downloads": 5, "page_url": "https://t/x"}]

        nexus = [{"source": "nexus", "name": "Deck", "downloads": 9, "page_url": "https://www.nexusmods.com/inscryption/mods/1"}]
        with (
            mock.patch.object(search, "search_thunderstore_mods", thunderstore),
            mock.patch.object(search, "search_nexus_mods", side_effect=[nexus, nexus, OSError()]),
        ):
            path = "/api/v1/mods/catalog?game_id=1092790&q=deck&live=1"
            new = self.phone.request_json("GET", path + "&nexus=1")[1]
            old = self.phone.request_json("GET", path)[1]
            down = self.phone.request_json("GET", path + "&nexus=1")[1]
        self.assertEqual(asked[0], ("Inscryption", "deck", "inscryption"))
        self.assertEqual([(m["name"], m["source"]) for m in new["items"]], [("Deck", "nexus"), ("My Mod", "thunderstore")])
        self.assertEqual(new["items"][0]["download_url"], "https://www.nexusmods.com/inscryption/mods/1")
        self.assertEqual(new["items"][1]["download_url"], "https://thunderstore.io/package/download/a_b/My_Mod/")
        self.assertEqual([m["source"] for m in old["items"]], ["thunderstore"])  # older phone apps refuse "nexus"
        self.assertEqual((new["unreachable"], down["unreachable"]), ([], ["Nexus Mods"]))


if __name__ == "__main__":
    unittest.main()
