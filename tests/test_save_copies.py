"""Backups that are also on this computer, and backups that are deleted.

A deleted backup cannot be brought back, so only the chosen one may go, and never half of it may stay looking whole.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from threading import Event, Thread
from typing import Any
from unittest import mock

from ally_companion.config import CompanionConfig, load_config
from ally_companion.features import auto_runs, saves
from ally_companion.safety import SafetyViolationError
from ally_companion.sync import (
    AUTO_HERE_FILE,
    NEVER_SYNCED_CONFIG_FIELDS,
    copies_on_this_computer,
    sync_save_snapshots,
)
from ally_companion.web.server import create_server
from tests.test_wave3_mods_ecosystem import _TempHandheldTransport


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.there = self.base / "Handheld" / "Saves"
        self.config_dir = self.base / "cfg"
        self.cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.45")
        env = mock.Mock(backup_root=str(self.base / "Handheld"))
        for patcher in (
            mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.config_dir)}),
            mock.patch("ally_companion.sync.discover_environment", return_value=env),
            mock.patch("ally_companion.features.saves.discover_environment", return_value=env),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.tx = _TempHandheldTransport()
        self.game("Hades", 1)
        self.folder("NativeFolders_1", "native_folders", "Hades", "Celeste")
        self.folder("pre_restore_1", "pre_restore", "Bastion")

    def game(self, name: str, version: int) -> None:
        """What Ludusavi keeps for one game. A new backup changes the mapping file."""
        path = self.there / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "save.dat").write_text(f"save {version}", encoding="utf-8")
        (path / "mapping.yaml").write_text(f'name: {name}\nbackups:\n  - when: "2026-12-0{version}T00:00:00Z"\n', encoding="utf-8")

    def folder(self, name: str, kind: str, *games: str) -> Path:
        path = self.there / name
        path.mkdir(parents=True)
        (path / "a.sav").write_text(name, encoding="utf-8")
        (path / "snapshot_manifest.json").write_text(json.dumps({
            "kind": kind, "created_at": "2026-12-01T00:00:00+00:00", "folders": [{"label": g} for g in games]}), encoding="utf-8")
        return path

    def listing(self) -> dict[str, Any]:
        out = saves.list_save_snapshots(self.tx)
        self.assertTrue(out["ok"], out)
        return out

    def copies(self) -> dict[str, Any]:
        return copies_on_this_computer(self.listing(), cfg=self.cfg)

    def copy(self, direction: str) -> dict[str, Any]:
        return sync_save_snapshots(self.tx, cfg=self.cfg, direction=direction)


class CopyTests(_Case):
    def test_it_knows_which_backups_are_here_too(self) -> None:
        self.assertEqual(set(self.copies()["state"].values()), {"no"})
        self.copy("to_computer")
        now = self.copies()
        self.assertEqual(now["state"], {"ludusavi_latest": "yes", "NativeFolders_1": "yes", "pre_restore_1": "yes"})
        self.assertEqual(now["only_here"], 0)
        self.game("Hades", 2)
        self.assertEqual(self.copies()["state"]["ludusavi_latest"], "different")
        self.copy("to_computer")
        self.game("Balatro", 1)
        self.assertEqual(self.copies()["state"]["ludusavi_latest"], "different")

    def test_a_copy_that_was_cut_off_does_not_count(self) -> None:
        self.copy("to_computer")
        here = Path(self.copies()["folder"]) / "Saves" / "NativeFolders_1"
        (here / "snapshot_manifest.json").unlink()  # it always arrives last
        self.assertEqual(self.copies()["state"]["NativeFolders_1"], "no")

    def test_each_direction_copies_only_that_way(self) -> None:
        self.copy("to_computer")
        gone = shutil.move(self.there / "NativeFolders_1", self.base / "away")
        shutil.move(self.there / "Hades", self.base / "Hades")
        self.folder("NativeFolders_2", "native_folders", "Celeste")
        self.assertEqual(self.copies()["only_here"], 2)
        self.assertEqual(self.copy("to_computer")["uploaded"], [])
        self.assertFalse((self.there / "NativeFolders_1").exists())
        self.folder("NativeFolders_3", "native_folders", "Celeste")
        back = self.copy("to_handheld")
        self.assertEqual((sorted(back["uploaded"]), back["downloaded"]), (["Hades", "NativeFolders_1"], []))
        self.assertEqual((self.there / "NativeFolders_1" / "a.sav").read_bytes(), (Path(gone) / "a.sav").read_bytes())
        self.assertEqual(self.copies()["state"]["NativeFolders_3"], "no")
        with self.assertRaises(SafetyViolationError):
            self.copy("sideways")

    def test_a_handheld_that_was_reset_does_not_push_out_the_good_copy(self) -> None:
        (self.there / "Hades" / "save.dat").write_text("100 hours", encoding="utf-8")
        self.copy("to_computer")
        device = Path(self.copies()["folder"])
        for minutes in range(5, 30, 5):
            self.game("Hades", minutes % 9)
            (self.there / "Hades" / "save.dat").write_text(f"{minutes} minutes", encoding="utf-8")
            self.copy("to_computer")
        self.assertEqual((device / "Ludusavi" / "Hades" / "save.dat").read_text(encoding="utf-8"), "25 minutes")
        kept = [p.read_text(encoding="utf-8") for p in device.glob("Ludusavi.previous/*/Hades/save.dat")]
        self.assertEqual(sorted(kept), ["10 minutes", "100 hours", "15 minutes", "20 minutes", "5 minutes"])

    def test_only_old_versions_with_enough_newer_ones_go(self) -> None:
        self.copy("to_computer")
        device = Path(self.copies()["folder"])
        for stamp in ("20200101-000000", "20200102-000000", "20200103-000000", "20200104-000000"):
            shutil.copytree(device / "Ludusavi" / "Hades", device / "Ludusavi.previous" / stamp / "Hades")
        shutil.copytree(device / "Ludusavi" / "Hades", device / "Ludusavi.previous" / "20200101-000000" / "Other")
        shutil.copytree(device / "Ludusavi" / "Hades", device / "Ludusavi.previous" / "Hades")  # as 1.0.0 kept it
        self.game("Hades", 2)
        self.copy("to_computer")
        left = {p.parent.name for p in device.glob("Ludusavi.previous/*/Hades")}
        self.assertEqual(len(left), 3)
        self.assertIn("20200104-000000", left)
        self.assertTrue((device / "Ludusavi.previous" / "20200101-000000" / "Other").is_dir())

    def test_what_a_clean_up_removed_does_not_come_back_by_itself(self) -> None:
        for name in ("Auto_1", "Auto_2"):
            self.folder(name, "automatic", "Hades")
        self.copy("to_computer")
        device = Path(self.copies()["folder"])
        shutil.rmtree(device / "Saves" / "Auto_1")  # removed here
        (device / AUTO_HERE_FILE).write_text(json.dumps({"removed": ["Auto_1"]}), encoding="utf-8")
        shutil.rmtree(self.there / "Auto_2")  # removed there
        note = {"format": 1, "removed": ["Auto_2"]}
        with mock.patch.object(auto_runs, "read_state", lambda _tx: auto_runs._state({"done": note})):
            out = self.copy("both")
        self.assertEqual((out["downloaded"], out["uploaded"]), ([], []))
        self.assertNotIn("Auto_1", self.copies()["state"])  # so the page does not ask for a copy of it
        self.assertEqual(self.copy("to_handheld")["uploaded"], ["Auto_2"])  # asked for by the person

    def test_a_damaged_copy_is_seen_and_replaced(self) -> None:
        with zipfile.ZipFile(self.there / "EmuDeckSaves_1.zip", "w") as zf:
            zf.writestr("saves/a.srm", "x" * 50)
        self.copy("to_computer")
        self.assertEqual(set(self.copies()["state"].values()), {"yes"})
        here = Path(self.copies()["folder"]) / "Saves"
        (here / "NativeFolders_1" / "a.sav").write_bytes(b"")
        (here / "EmuDeckSaves_1.zip").write_bytes(b"PK")
        state = self.copies()["state"]
        self.assertEqual((state["NativeFolders_1"], state["EmuDeckSaves_1.zip"]), ("different", "different"))
        self.copy("to_computer")
        self.assertEqual(set(self.copies()["state"].values()), {"yes"})
        self.assertEqual((here / "NativeFolders_1" / "a.sav").read_text(encoding="utf-8"), "NativeFolders_1")
        # The one that can still be read was kept as well. Two bytes of a zip file are only an unfinished copy.
        self.assertEqual([p.name for p in here.parent.glob("Saves.previous/*/*")], ["NativeFolders_1"])

    def test_the_choice_belongs_to_this_computer(self) -> None:
        self.assertLessEqual({"copy_saves_here", "look_for_saves_at_start"}, set(NEVER_SYNCED_CONFIG_FIELDS))
        self.config_dir.mkdir()
        for stored, expected in (("true", True), ("false", False), ('"yes"', False)):
            (self.config_dir / "config.json").write_text(f'{{"mode": "remote_ssh", "copy_saves_here": {stored}, "look_for_saves_at_start": {stored}}}', encoding="utf-8")
            self.assertIs(load_config().copy_saves_here, expected)
            self.assertIs(load_config().look_for_saves_at_start, expected)


class DeleteTests(_Case):
    def tree(self) -> dict[str, bytes]:
        return {p.relative_to(self.there).as_posix(): p.read_bytes() for p in self.there.rglob("*") if p.is_file()}

    def delete(self, name: str, **kw: Any) -> dict[str, Any]:
        return saves.delete_save_snapshot(self.tx, snapshot_id=name, **kw)

    def test_only_the_chosen_backup_goes(self) -> None:
        before = self.tree()
        look = self.delete("NativeFolders_1")
        self.assertEqual((look["dry_run"], look["only_backup_of"]), (True, ["Celeste"]))  # Hades has another one
        self.assertEqual(self.tree(), before)
        os.chmod(self.there / "NativeFolders_1" / "a.sav", 0o444)
        self.delete("NativeFolders_1", dry_run=False)
        self.assertEqual(self.tree(), {k: v for k, v in before.items() if not k.startswith("NativeFolders_1/")})
        self.assertEqual(sorted(p.name for p in self.there.iterdir()), ["Hades", "pre_restore_1"])
        with self.assertRaisesRegex(SafetyViolationError, "not on the handheld any more"):
            self.delete("NativeFolders_1", dry_run=False)

    def test_a_zip_can_be_deleted_too(self) -> None:
        with zipfile.ZipFile(self.there / "EmuDeckSaves_1.zip", "w") as zf:
            zf.writestr("saves/a.srm", "x")
        self.delete("EmuDeckSaves_1.zip", dry_run=False)
        self.assertFalse((self.there / "EmuDeckSaves_1.zip").exists())

    @unittest.skipIf(os.name == "nt", "Windows has no such names")
    def test_a_name_with_a_space_in_front_is_another_backup(self) -> None:
        for name in ("a.zip", " a.zip"):
            with zipfile.ZipFile(self.there / name, "w") as zf:
                zf.writestr("saves/a.srm", name)
        with self.assertRaises(SafetyViolationError):
            self.delete(" a.zip", dry_run=False)
        self.assertTrue((self.there / "a.zip").exists())

    def test_an_incomplete_backup_does_not_count_as_another_one(self) -> None:
        more = self.folder("NativeFolders_2", "native_folders", "Celeste") / "snapshot_manifest.json"
        self.assertEqual(self.delete("NativeFolders_1")["only_backup_of"], [])
        found = json.loads(more.read_text(encoding="utf-8"))
        for change in ({"skipped_files": [{"path": "x"}]}, {"folders": [{"label": "Celeste", "file_count": 0}]}):
            more.write_text(json.dumps({**found, **change}), encoding="utf-8")
            self.assertEqual(self.delete("NativeFolders_1")["only_backup_of"], ["Celeste"])

    def test_a_zip_names_all_its_folders(self) -> None:
        with zipfile.ZipFile(self.there / "old.zip", "w") as zf:
            for n in range(14):
                zf.writestr(f"Game {n}/a.srm", "x")
        self.assertEqual(len(self.delete("old.zip")["only_backup_of"]), 14)

    def test_what_is_not_an_old_backup_stays(self) -> None:
        (self.there / "My own folder").mkdir()
        (self.there / "My own folder" / "notes.txt").write_text("mine", encoding="utf-8")
        before = self.tree()
        for name in ("ludusavi_latest", "Hades", "My own folder", "missing", "..", "../Saves", "NativeFolders_1/a.sav", "", "C:\\"):
            with self.subTest(name), self.assertRaises(SafetyViolationError):
                self.delete(name, dry_run=False)
        self.assertEqual(self.tree(), before)

    @unittest.skipIf(os.name == "nt", "needs a right that Windows users do not have")
    def test_a_link_is_never_followed(self) -> None:
        outside = self.base / "outside"
        shutil.copytree(self.there / "NativeFolders_1", outside)
        (self.there / "NativeFolders_9").symlink_to(outside, target_is_directory=True)
        (self.there / "NativeFolders_1" / "more").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(SafetyViolationError):
            self.delete("NativeFolders_9", dry_run=False)
        self.delete("NativeFolders_1", dry_run=False)
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["a.sav", "snapshot_manifest.json"])

    def test_half_deleted_is_never_shown_and_goes_next_time(self) -> None:
        rest = self.there / ".ally-deleting-NativeFolders_0"
        shutil.copytree(self.there / "NativeFolders_1", rest)
        self.assertNotIn(rest.name, [s["snapshot_id"] for s in self.listing()["snapshots"]])
        self.assertNotIn(rest.name, self.copy("to_computer")["downloaded"])
        self.delete("pre_restore_1", dry_run=False)
        self.assertFalse(rest.exists())

    def test_single_saves_do_not_count_as_another_backup(self) -> None:
        self.folder("ChosenSaves_1", "chosen_saves", "Celeste")
        self.assertEqual(self.delete("NativeFolders_1")["only_backup_of"], ["Celeste"])
        self.assertEqual(self.delete("pre_restore_1")["only_backup_of"], [])  # these saves were replaced on purpose


class PageTests(_Case):
    def setUp(self) -> None:
        super().setUp()
        server, self.state = create_server(port=0, cfg=self.cfg, transport_override=self.tx)
        Thread(target=server.serve_forever, daemon=True).start()
        for stop in (self.state.cleanup, server.server_close, server.shutdown):
            self.addCleanup(stop)

    def call(self, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.state.port}{path}", data=None if body is None else json.dumps(body).encode(),
            headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            out: dict[str, Any] = json.loads(resp.read())
        return out

    def finish(self, out: dict[str, Any]) -> Any:
        deadline = time.monotonic() + 20
        while (job := self.state.job_manager.get(out["job"]["job_id"])).status in ("queued", "running") and time.monotonic() < deadline:
            time.sleep(0.02)
        return job

    def test_copy_then_delete_here_and_there(self) -> None:
        job = self.finish(self.call("/api/saves/copy", {"direction": "to_computer"}))
        self.assertEqual((job.status, job.message), ("completed", "3 save backups copied to this computer."), job.error)
        copies = self.call("/api/saves/snapshots")["copies"]
        self.assertEqual((set(copies["state"].values()), copies["always"]), ({"yes"}, False))
        here = Path(copies["folder"]) / "Saves"
        self.assertTrue(self.call("/api/saves/delete", {"snapshot_id": "NativeFolders_1"})["dry_run"])
        self.assertTrue((self.there / "NativeFolders_1").is_dir())
        self.call("/api/saves/delete", {"snapshot_id": "NativeFolders_1", "dry_run": False})
        self.assertTrue((here / "NativeFolders_1").is_dir())
        self.assertEqual(self.call("/api/saves/snapshots")["copies"]["only_here"], 1)
        self.call("/api/saves/delete", {"snapshot_id": "pre_restore_1", "dry_run": False, "also_here": True})
        self.assertEqual([p.name for p in here.iterdir()], ["NativeFolders_1"])

    def test_a_copy_that_cannot_be_deleted_here_is_a_warning(self) -> None:
        self.copy("to_computer")
        with mock.patch("ally_companion.web.server.delete_copy_on_this_computer", side_effect=PermissionError(13, "in use")):
            out = self.call("/api/saves/delete", {"snapshot_id": "NativeFolders_1", "dry_run": False, "also_here": True})
        self.assertEqual((out["ok"], out["deleted_here"]), (True, False))
        self.assertIn("in use", out["warnings"][-1])

    def test_choosing_another_handheld_during_a_backup_mixes_nothing_up(self) -> None:
        self.state.config.copy_saves_here = True
        first, asked = self.state.make_transport(), []
        def back_up(tx: Any, *_a: Any, **_k: Any) -> dict[str, Any]:
            asked.append(tx)
            self.state.transport_override = mock.Mock(name="the second handheld")
            return {"ok": True, "games_saved": 1, "backup_dir": "D:/x"}

        def copy(tx: Any, *, cfg: CompanionConfig, **_k: Any) -> dict[str, Any]:
            asked.extend([tx, cfg.host])
            return {"conflicts": [], "warnings": ["1 backup has a name this computer cannot store."]}

        with (
            mock.patch("ally_companion.web.server.load_scan", return_value={"scan": {"games": [{"name": "Hades"}]}, "skip": []}),
            mock.patch("ally_companion.web.server.store_scan"),
            mock.patch("ally_companion.web.server.back_up_chosen", side_effect=back_up),
            mock.patch("ally_companion.web.server.sync_save_snapshots", side_effect=copy),
        ):
            job = self.finish(self.call("/api/saves/backup-chosen", {"games": ["Hades"], "parts": {}}))
        self.assertEqual(asked, [first, first, "192.168.1.45"])
        self.assertEqual(job.result.get("copy_problem"), "1 backup has a name this computer cannot store.")
        self.assertNotIn("copied_here", job.result)

    def test_looking_at_the_start_is_off_until_chosen_and_then_kept(self) -> None:
        self.assertIs(self.call("/api/overview")["config"]["look_for_saves_at_start"], False)
        self.assertTrue(self.call("/api/saves/look-at-start", {"on": True})["on"])
        self.assertIs(load_config().look_for_saves_at_start, True)
        self.call("/api/saves/look-at-start", {"on": "yes"})
        self.assertIs(load_config().look_for_saves_at_start, False)

    def test_a_page_that_is_loaded_again_does_not_look_again(self) -> None:
        self.assertIs(self.call("/api/overview")["config"]["looked_for_saves"], False)
        go_on = Event()
        self.addCleanup(go_on.set)
        with mock.patch("ally_companion.web.server.find_saves", side_effect=lambda *_a, **_k: go_on.wait(20) and {"games": []}) as search:
            first = self.call("/api/saves/find", {})["job"]
            self.assertEqual(self.call("/api/saves/find", {})["job"]["job_id"], first["job_id"])  # a second window shares it
            go_on.set()
            self.finish({"job": first})
        search.assert_called_once()
        self.assertIs(self.call("/api/overview")["config"]["looked_for_saves"], True)
        self.assertEqual(first["job_type"], "saves.find")

    def test_nothing_is_deleted_while_something_else_runs(self) -> None:
        with self.state.lock_manager.acquire("saves.backup", holder="test"), self.assertRaises(urllib.error.HTTPError) as caught:
            self.call("/api/saves/delete", {"snapshot_id": "NativeFolders_1", "dry_run": False})
        self.assertEqual(caught.exception.code, 409)
        caught.exception.close()
        self.assertTrue((self.there / "NativeFolders_1").is_dir())

    def test_a_backup_can_be_copied_by_itself_and_a_failed_copy_is_not_a_failed_backup(self) -> None:
        scan = {"games": [{"name": "Hades"}], "scanned_at": 1}
        made = {"ok": True, "games_saved": 1, "backup_dir": "D:/x"}
        with (
            mock.patch("ally_companion.web.server.load_scan", return_value={"scan": scan, "skip": []}),
            mock.patch("ally_companion.web.server.store_scan"),
            mock.patch("ally_companion.web.server.back_up_chosen", side_effect=lambda *_a, **_k: dict(made)),
        ):
            def back_up() -> dict[str, Any]:
                job = self.finish(self.call("/api/saves/backup-chosen", {"games": ["Hades"], "parts": {}}))
                self.assertEqual(job.status, "completed", job.error)
                result: dict[str, Any] = job.result
                return result

            self.assertEqual(back_up(), made)
            self.assertEqual(self.copies()["state"]["ludusavi_latest"], "no")
            self.assertTrue(self.call("/api/saves/copy-always", {"on": True})["always"])
            self.assertTrue(back_up()["copied_here"])
            self.assertEqual(self.copies()["state"]["ludusavi_latest"], "yes")
            with mock.patch("ally_companion.web.server.sync_save_snapshots", side_effect=SafetyViolationError("No space.")):
                out = back_up()
            self.assertEqual((out["ok"], out["copy_problem"]), (True, "No space."))


if __name__ == "__main__":
    unittest.main()
