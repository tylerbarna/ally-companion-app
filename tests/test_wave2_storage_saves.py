from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ally_companion.discovery.hardware import HardwareProfile
from ally_companion.discovery.paths import DiscoveredEnvironment
from ally_companion.features.cleaner import preview_or_clean_orphaned_caches
from ally_companion.features.presets import PRESET_DEFINITIONS
from ally_companion.features.saves import (
    check_cloud_save_sync_health,
    list_save_snapshots,
    parse_ludusavi_api_output,
    preview_or_restore_save_snapshot,
    run_save_backup,
)
from ally_companion.features.storage import (
    list_installed_games,
    preview_or_archive_steam_game,
    preview_or_move_steam_game,
    preview_or_restore_archived_game,
    request_graceful_steam_shutdown,
    run_steam_move_with_progress,
)
from ally_companion.features.transfers import (
    list_remote_directory,
    list_transfer_roots,
    pull_file_from_handheld,
    send_file_to_handheld,
)
from ally_companion.jobs import JobManager
from ally_companion.safety import (
    SAFETY_SPACE_BUFFER_BYTES,
    SafetyViolationError,
    record_rollback_manifest,
    restore_rollback_manifest,
    validate_storage_move,
)
from ally_companion.transport.base import DEFAULT_TRANSFER_CHUNK_SIZE, CommandResult
from ally_companion.transport.local_windows import _staged_copy_with_sha256


class _LocalPythonTransport:
    """Executes real Python scripts and staged SHA-256 transfers locally inside temporary directories."""

    mode_name = "remote_ssh"
    target_label = "Local Test Handheld"

    def __init__(
        self,
        *,
        ps_stdout: str = "explorer",
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.ps_stdout = ps_stdout
        self.extra_env = dict(extra_env or {})
        self.ps_scripts: list[str] = []
        self.python_scripts: list[str] = []

    def probe(self) -> dict:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        self.ps_scripts.append(script)
        return CommandResult(0, self.ps_stdout, "")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.python_scripts.append(script)
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", **self.extra_env}
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-u", "-"],
            input=script,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        return CommandResult(proc.returncode, proc.stdout, proc.stderr)

    def upload_file(
        self,
        local_path: str | Path,
        remote_win_path: str,
        *,
        chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
        progress_cb: Any | None = None,
    ) -> dict[str, Any]:
        src_p = Path(local_path)
        dst_p = Path(remote_win_path)
        written, digest = _staged_copy_with_sha256(
            src_p,
            dst_p,
            chunk_size=chunk_size,
            progress_cb=progress_cb,
        )
        return {
            "ok": True,
            "bytes": written,
            "sha256": digest,
            "local_path": str(src_p),
            "remote_path": str(dst_p),
        }

    def download_file(
        self,
        remote_win_path: str,
        local_path: str | Path,
        *,
        chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
        progress_cb: Any | None = None,
    ) -> dict[str, Any]:
        src_p = Path(remote_win_path)
        dst_p = Path(local_path)
        written, digest = _staged_copy_with_sha256(
            src_p,
            dst_p,
            chunk_size=chunk_size,
            progress_cb=progress_cb,
        )
        return {
            "ok": True,
            "bytes": written,
            "sha256": digest,
            "local_path": str(dst_p),
            "remote_path": str(src_p),
        }


def _mock_hardware(model: str = "RC72LA") -> HardwareProfile:
    return HardwareProfile(
        manufacturer="ASUSTeK COMPUTER INC.",
        model=model,
        system_family="ROG Ally",
        device_class="rog_ally_x",
        friendly_name="ASUS ROG Ally X",
        total_ram_gb=24.0,
        os_caption="Windows 11 Home",
        os_build="26200",
        advisories=[],
    )


class TestWave2StorageTransfersSavesCleaner(unittest.TestCase):
    def test_preset_driver_non_interference_and_rc71l_size_aware_advisory(self) -> None:
        self.assertNotIn("wifi_no_power_save", PRESET_DEFINITIONS)
        self.assertEqual(
            set(PRESET_DEFINITIONS.keys()),
            {"hibernate_on_power_button", "disable_fast_startup", "bag_safe_wake_guard"},
        )

        small_rc71l = validate_storage_move(
            store_type="steam",
            dest_fs="exFAT",
            running_processes=[],
            transfer_bytes=5 * 1024**3,
            dest_free_bytes=120 * 1024**3,
            hardware_model="ROG Ally RC71L_RC71L",
        )
        self.assertEqual(len(small_rc71l["advisories"]), 1)
        self.assertFalse(any(">20 GiB" in a for a in small_rc71l["advisories"]))

        large_rc71l = validate_storage_move(
            store_type="steam",
            dest_fs="exFAT",
            running_processes=[],
            transfer_bytes=25 * 1024**3,
            dest_free_bytes=120 * 1024**3,
            hardware_model="ROG Ally RC71L_RC71L",
        )
        self.assertEqual(len(large_rc71l["advisories"]), 2)
        self.assertTrue(any("25.0 GiB" in a and ">20 GiB" in a and "Cold Archive" in a for a in large_rc71l["advisories"]))

        ally_x_large = validate_storage_move(
            store_type="steam",
            dest_fs="exFAT",
            running_processes=[],
            transfer_bytes=45 * 1024**3,
            dest_free_bytes=120 * 1024**3,
            hardware_model="ROG Ally X RC72LA",
        )
        self.assertEqual(ally_x_large["advisories"], [])

        rc71l_ntfs = validate_storage_move(
            store_type="steam",
            dest_fs="NTFS",
            running_processes=[],
            transfer_bytes=45 * 1024**3,
            dest_free_bytes=120 * 1024**3,
            hardware_model="ROG Ally RC71L",
        )
        self.assertEqual(rc71l_ntfs["advisories"], [])

    def test_vdf_parse_and_write_failures_abort_move_keeping_source_untouched(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_lib = root / "SteamC"
            dst_lib = root / "CardD" / "SteamLibrary"
            src_sa = src_lib / "steamapps"
            src_game = src_sa / "common" / "Hollow Knight"
            src_game.mkdir(parents=True)
            payload = b"hollow-knight-binary-assets-12345"
            (src_game / "hollow_knight.exe").write_bytes(payload)
            src_acf = src_sa / "appmanifest_367520.acf"
            src_acf.write_text(
                '"AppState"\n{\n\t"appid"\t\t"367520"\n\t"name"\t\t"Hollow Knight"\n'
                '\t"installdir"\t\t"Hollow Knight"\n\t"SizeOnDisk"\t\t"33"\n}\n',
                encoding="utf-8",
            )
            vdf_file = src_sa / "libraryfolders.vdf"
            vdf_file.write_text(
                '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"'
                + str(src_lib)
                + '"\n\t\t<<<CORRUPT_SYNTAX>>>\n\t}\n}\n',
                encoding="utf-8",
            )

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(src_lib),
                steam_libraries=[str(src_lib), str(dst_lib)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[
                    {"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 100 * 1024**3, "total_bytes": 500 * 1024**3},
                    {"letter": "D", "root": "D:\\", "fs": "exFAT", "free_bytes": 100 * 1024**3, "total_bytes": 256 * 1024**3},
                ],
                backup_root=str(root / "AllyCompanion"),
                user_profile=str(root / "User"),
            )
            transport = _LocalPythonTransport()

            def _patched_list_games(_tr: Any, preferred_data_root: str = "", **_kw: Any) -> dict:
                res = list_installed_games.__wrapped__(_tr, preferred_data_root) if hasattr(list_installed_games, "__wrapped__") else None
                assert res is None
                return {
                    "volumes": fake_env.volumes,
                    "steam_path": str(src_lib),
                    "steam_libraries": [str(src_lib), f"D:\\{dst_lib.name}"],
                    "games": [
                        {
                            "store": "steam",
                            "id": "367520",
                            "name": "Hollow Knight",
                            "drive": "C",
                            "library": str(src_lib),
                            "installdir": "Hollow Knight",
                            "install_dir": str(src_game),
                            "size_bytes": len(payload),
                            "acf_path": str(src_acf),
                            "filesystem": "NTFS",
                            "can_move_to_sd": True,
                        }
                    ],
                }

            # Case 1: Malformed VDF aborts move via preview_or_move_steam_game and cleans up dest_dir
            inv_for_posix = {
                "volumes": fake_env.volumes,
                "steam_path": str(src_lib),
                "steam_libraries": [str(src_lib)],
                "games": _patched_list_games(transport)["games"],
            }
            with (
                mock.patch("ally_companion.features.storage.detect_hardware_profile", return_value=_mock_hardware()),
                mock.patch("ally_companion.features.storage.list_installed_games", return_value=inv_for_posix),
                mock.patch("ally_companion.features.storage._validate_target_path_allow_posix", side_effect=lambda p: str(dst_lib) if p == r"D:\SteamLibrary" else p),
            ):
                # Force dest_lib resolution to our POSIX temp path while exercising preview_or_move_steam_game end-to-end
                inv_with_dst = {
                    **inv_for_posix,
                    "steam_libraries": [str(src_lib)],
                }
                # Test missing/unwritable VDF directory failure as well as corrupt syntax failure
                with self.assertRaisesRegex(SafetyViolationError, "Steam's list of game folders could not be updated"):
                    # Point steam_libraries to include a D:-prefixed lookup mapped by monkeypatching next/dest_lib via existing_dest_lib?
                    # Even cleaner: run preview_or_move_steam_game where run_python maps D:\SteamLibrary -> str(dst_lib)
                    orig_run_py = transport.run_python

                    def _remap_run_py(script: str, timeout: int = 30) -> CommandResult:
                        mapped = script.replace(json.dumps(r"D:\SteamLibrary"), json.dumps(str(dst_lib)))
                        return orig_run_py(mapped, timeout=timeout)

                    with mock.patch.object(transport, "run_python", side_effect=_remap_run_py):
                        preview_or_move_steam_game(
                            transport,
                            appid="367520",
                            dest_drive_letter="D",
                            dry_run=False,
                        )

            self.assertTrue((src_game / "hollow_knight.exe").is_file())
            self.assertEqual((src_game / "hollow_knight.exe").read_bytes(), payload)
            self.assertTrue(src_acf.is_file())
            self.assertFalse((dst_lib / "steamapps" / "common" / "Hollow Knight").exists())
            self.assertFalse((dst_lib / "steamapps" / "appmanifest_367520.acf").exists())

            # Case 2: VDF replaced by a directory (simulated write/open failure) also aborts safely
            vdf_file.unlink()
            vdf_file.mkdir()
            with (
                mock.patch("ally_companion.features.storage.detect_hardware_profile", return_value=_mock_hardware()),
                mock.patch("ally_companion.features.storage.list_installed_games", return_value=inv_with_dst),
                mock.patch.object(transport, "run_python", side_effect=_remap_run_py),
                self.assertRaisesRegex(SafetyViolationError, "Steam's list of game folders could not be updated"),
            ):
                preview_or_move_steam_game(
                    transport,
                    appid="367520",
                    dest_drive_letter="D",
                    dry_run=False,
                )
            self.assertEqual((src_game / "hollow_knight.exe").read_bytes(), payload)
            self.assertTrue(src_acf.is_file())
            self.assertFalse((dst_lib / "steamapps" / "common" / "Hollow Knight").exists())

            # Case 3: Valid VDF succeeds, writes AllyCompanionLibrary label (never hardcoded AllySD), and verifies re-parsed VDF
            vdf_file.rmdir()
            vdf_file.write_text(
                '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"'
                + str(src_lib)
                + '"\n\t\t"label"\t\t""\n\t\t"apps"\n\t\t{\n\t\t\t"367520"\t\t"33"\n\t\t}\n\t}\n}\n',
                encoding="utf-8",
            )
            with (
                mock.patch("ally_companion.features.storage.detect_hardware_profile", return_value=_mock_hardware()),
                mock.patch("ally_companion.features.storage.list_installed_games", return_value=inv_with_dst),
                mock.patch.object(transport, "run_python", side_effect=_remap_run_py),
            ):
                ok_move = preview_or_move_steam_game(
                    transport,
                    appid="367520",
                    dest_drive_letter="D",
                    dry_run=False,
                )
            self.assertTrue(ok_move["ok"])
            self.assertFalse(src_game.exists())
            self.assertEqual(
                (dst_lib / "steamapps" / "common" / "Hollow Knight" / "hollow_knight.exe").read_bytes(),
                payload,
            )
            vdf_after = vdf_file.read_text(encoding="utf-8")
            # A drive with its own name (GitHub's Windows machines) keeps it; otherwise the fallback is used.
            self.assertRegex(vdf_after.split('"1"', 1)[1], r'"label"\t\t"[^"]+"')
            self.assertNotIn("AllySD", vdf_after)
            self.assertIn('"367520"', vdf_after)

    def test_steam_cold_archive_and_restore_roundtrip_with_multistore_and_async_move(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam_c = root / "SteamC"
            archive_d = root / "SteamArchiveD"
            xbox_c = root / "XboxGames"
            epic_manifests = root / "EpicManifests"
            epic_install = root / "EpicGames" / "CelesteEpic"
            xbox_game = xbox_c / "Forza Horizon"
            xbox_game.mkdir(parents=True)
            (xbox_game / "content.pak").write_bytes(b"X" * 4096)
            epic_install.mkdir(parents=True)
            (epic_install / "Celeste.exe").write_bytes(b"E" * 2048)
            epic_manifests.mkdir(parents=True)
            (epic_manifests / "celeste.item").write_text(
                json.dumps({
                    "AppName": "CelesteEpicApp",
                    "DisplayName": "Celeste (Epic)",
                    "InstallLocation": str(epic_install),
                    "InstallSize": 2048,
                }),
                encoding="utf-8",
            )

            sa_c = steam_c / "steamapps"
            game_c = sa_c / "common" / "Cyberpunk 2077"
            (game_c / "bin" / "x64").mkdir(parents=True)
            exe_bytes = b"CP2077_BINARY_PAYLOAD_" * 200
            archive_bytes = b"ARCHIVE_PC_CONTENT_" * 300
            (game_c / "bin" / "x64" / "Cyberpunk2077.exe").write_bytes(exe_bytes)
            (game_c / "archive.dat").write_bytes(archive_bytes)
            expected_total = len(exe_bytes) + len(archive_bytes)

            acf_c = sa_c / "appmanifest_1091500.acf"
            acf_c.write_text(
                f'"AppState"\n{{\n\t"appid"\t\t"1091500"\n\t"name"\t\t"Cyberpunk 2077"\n'
                f'\t"installdir"\t\t"Cyberpunk 2077"\n\t"SizeOnDisk"\t\t"{expected_total}"\n}}\n',
                encoding="utf-8",
            )
            vdf_file = sa_c / "libraryfolders.vdf"
            vdf_file.write_text(
                '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"'
                + str(steam_c)
                + f'"\n\t\t"label"\t\t"NVMe"\n\t\t"apps"\n\t\t{{\n\t\t\t"1091500"\t\t"{expected_total}"\n\t\t}}\n\t}}\n}}\n',
                encoding="utf-8",
            )

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(steam_c),
                steam_libraries=[str(steam_c)],
                xbox_roots=[str(xbox_c)],
                emulation_roots=[],
                volumes=[
                    {"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 250 * 1024**3, "total_bytes": 1000 * 1024**3},
                    {"letter": "D", "root": "D:\\", "fs": "exFAT", "free_bytes": 200 * 1024**3, "total_bytes": 512 * 1024**3},
                ],
                backup_root=str(root / "AllyCompanion"),
                user_profile=str(root / "User"),
            )
            transport = _LocalPythonTransport(
                extra_env={
                    "ALLY_COMPANION_EPIC_MANIFESTS": str(epic_manifests),
                    "ALLY_COMPANION_STEAM_ARCHIVES": str(archive_d),
                }
            )

            with (
                mock.patch("ally_companion.features.storage.discover_environment", return_value=fake_env),
                mock.patch("ally_companion.features.storage.detect_hardware_profile", return_value=_mock_hardware()),
            ):
                # Multi-store discovery checks Xbox real size + Epic read-only flag
                inv0 = list_installed_games(transport)
                by_store = {g["store"]: g for g in inv0["games"]}
                self.assertEqual(by_store["xbox"]["size_bytes"], 4096)
                self.assertFalse(by_store["xbox"]["can_move_to_sd"])
                self.assertEqual(by_store["epic"]["name"], "Celeste (Epic)")
                self.assertFalse(by_store["epic"]["can_move_to_sd"])
                self.assertTrue(by_store["steam"]["can_move_to_sd"])

                # Preview and execute Cold Archive
                prev_arch = preview_or_archive_steam_game(
                    transport,
                    appid="1091500",
                    archive_drive_letter="D",
                    dry_run=True,
                    archive_root_override=str(archive_d),
                )
                self.assertTrue(prev_arch["dry_run"])
                self.assertEqual(prev_arch["action"], "archive")

                arch_res = preview_or_archive_steam_game(
                    transport,
                    appid="1091500",
                    archive_drive_letter="D",
                    dry_run=False,
                    archive_root_override=str(archive_d),
                )
                self.assertTrue(arch_res["ok"])
                self.assertEqual(arch_res["files"], 2)
                self.assertEqual(arch_res["bytes"], expected_total)
                self.assertFalse(game_c.exists())
                self.assertFalse(acf_c.exists())
                self.assertTrue((archive_d / "steamapps" / "common" / "Cyberpunk 2077" / "archive.dat").is_file())

                # Archived AppID must be unregistered from active libraryfolders.vdf
                vdf_archived = vdf_file.read_text(encoding="utf-8")
                self.assertNotIn("1091500", vdf_archived)
                self.assertNotIn("SteamArchiveD", vdf_archived)

                # list_installed_games now surfaces store == "steam_archived" with can_move_to_sd == False
                inv_mid = list_installed_games(transport)
                archived_entry = next(g for g in inv_mid["games"] if g["id"] == "1091500")
                self.assertEqual(archived_entry["store"], "steam_archived")
                self.assertFalse(archived_entry["can_move_to_sd"])

                # Preview and execute Restore back to C: NVMe
                prev_rest = preview_or_restore_archived_game(
                    transport,
                    appid="1091500",
                    dest_drive_letter="C",
                    dry_run=True,
                    dest_library_override=str(steam_c),
                )
                self.assertTrue(prev_rest["dry_run"])
                self.assertEqual(prev_rest["action"], "restore")

                rest_res = preview_or_restore_archived_game(
                    transport,
                    appid="1091500",
                    dest_drive_letter="C",
                    dry_run=False,
                    dest_library_override=str(steam_c),
                )
                self.assertTrue(rest_res["ok"])
                self.assertEqual(rest_res["files"], 2)
                self.assertEqual(rest_res["bytes"], expected_total)
                self.assertEqual((game_c / "bin" / "x64" / "Cyberpunk2077.exe").read_bytes(), exe_bytes)
                self.assertEqual((game_c / "archive.dat").read_bytes(), archive_bytes)
                self.assertTrue(acf_c.is_file())
                self.assertFalse((archive_d / "steamapps" / "common" / "Cyberpunk 2077").exists())

                vdf_restored = vdf_file.read_text(encoding="utf-8")
                self.assertIn('"1091500"', vdf_restored)

                # Verify async move with JobManager progress reporting
                sd_lib = root / "PlayableSD" / "SteamLibrary"
                fake_env_sd = DiscoveredEnvironment(
                    username="Player",
                    steam_path=str(steam_c),
                    steam_libraries=[str(steam_c)],
                    xbox_roots=[],
                    emulation_roots=[],
                    volumes=fake_env.volumes,
                    backup_root=str(root / "AllyCompanion"),
                    user_profile=str(root / "User"),
                )
                orig_py = transport.run_python

                def _remap_sd_py(script: str, timeout: int = 30) -> CommandResult:
                    return orig_py(script.replace(json.dumps(r"D:\SteamLibrary"), json.dumps(str(sd_lib))), timeout=timeout)

                jm = JobManager()
                with (
                    mock.patch("ally_companion.features.storage.discover_environment", return_value=fake_env_sd),
                    mock.patch("ally_companion.features.storage._validate_target_path_allow_posix", side_effect=lambda p: str(sd_lib) if p == r"D:\SteamLibrary" else p),
                    mock.patch.object(transport, "run_python", side_effect=_remap_sd_py),
                    jm.subscription() as sub_q,
                ):
                    # Adjust game drive to C so preview_or_move_steam_game moves C -> D
                    orig_list = list_installed_games

                    def _list_with_c_drive(*args: Any, **kwargs: Any) -> dict:
                        d = orig_list(*args, **kwargs)
                        for g in d["games"]:
                            if g["id"] == "1091500":
                                g["drive"] = "C"
                        return d

                    with mock.patch("ally_companion.features.storage.list_installed_games", side_effect=_list_with_c_drive):
                        job = jm.submit(
                            "steam_move",
                            lambda rep: run_steam_move_with_progress(
                                transport,
                                appid="1091500",
                                dest_drive_letter="D",
                                progress=rep,
                                poll_interval_seconds=0.05,
                            ),
                        )
                        while True:
                            ev = sub_q.get(timeout=30)
                            if ev["job_id"] == job.job_id and ev["event"] in ("completed", "failed", "cancelled"):
                                self.assertEqual(ev["event"], "completed", ev["job"].get("error"))
                                break

                final_job = jm.get(job.job_id)
                assert final_job is not None
                self.assertEqual(final_job.status, "completed")
                self.assertEqual(final_job.bytes_done, expected_total)
                self.assertTrue((sd_lib / "steamapps" / "common" / "Cyberpunk 2077" / "archive.dat").is_file())

        # Graceful Session 1 Steam shutdown verification (never taskkill /F or Stop-Process)
        ps_transport = _LocalPythonTransport(
            ps_stdout=json.dumps({"ok": True, "already_closed": False, "closed": True, "elapsed_seconds": 1.2, "remaining_processes": []})
        )
        shut_res = request_graceful_steam_shutdown(ps_transport, wait_seconds=10)
        self.assertTrue(shut_res["ok"])
        self.assertTrue(shut_res["closed"])
        dispatched_ps = ps_transport.ps_scripts[0]
        self.assertIn("Register-ScheduledTask", dispatched_ps)
        self.assertIn("-LogonType Interactive", dispatched_ps)
        self.assertIn("-shutdown", dispatched_ps)
        self.assertIn("Unregister-ScheduledTask", dispatched_ps)
        self.assertNotIn("taskkill", dispatched_ps.lower())
        self.assertNotIn("stop-process", dispatched_ps.lower())

    def test_file_transfer_allowlist_guards_space_buffer_and_sha256_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup_root = root / "AllyCompanion"
            user_prof = root / "UserProfile"
            emu_root = root / "Emulation"
            (emu_root / "roms" / "snes").mkdir(parents=True)
            (backup_root / "Saves").mkdir(parents=True)
            saved_zip = backup_root / "Saves" / "EmuDeckSaves_demo.zip"
            saved_zip.write_bytes(b"READONLY_SAVE_ARCHIVE_BYTES")

            def _make_env(free_bytes: int = 50 * 1024**3) -> DiscoveredEnvironment:
                return DiscoveredEnvironment(
                    username="Player",
                    steam_path="",
                    steam_libraries=[],
                    xbox_roots=[],
                    emulation_roots=[str(emu_root)],
                    volumes=[
                        {"letter": "D", "root": "D:\\", "fs": "exFAT", "free_bytes": free_bytes, "total_bytes": 256 * 1024**3},
                    ],
                    backup_root=str(backup_root),
                    user_profile=str(user_prof),
                )

            transport = _LocalPythonTransport()
            local_src_dir = root / "pc_local"
            local_src_dir.mkdir()
            rom_payload = os.urandom(32_768)
            expected_sha = hashlib.sha256(rom_payload).hexdigest()
            local_rom = local_src_dir / "ChronoTrigger.sfc"
            local_rom.write_bytes(rom_payload)

            with mock.patch("ally_companion.features.transfers.discover_environment", return_value=_make_env()):
                roots_info = list_transfer_roots(transport)
                by_id = {r["id"]: r for r in roots_info["roots"]}
                self.assertEqual(
                    set(by_id.keys()),
                    {"inbox", "downloads", "screenshots", "emulation_roms", "save_backups"},
                )
                self.assertTrue(by_id["inbox"]["writable"])
                self.assertTrue(by_id["emulation_roms"]["writable"])
                self.assertFalse(by_id["save_backups"]["writable"])

                # Block unknown/unlisted roots
                for bad_root in ("system32", "c_windows", "", "../inbox"):
                    with self.assertRaises(SafetyViolationError):
                        list_remote_directory(transport, root_id=bad_root)

                # Block writes into read-only save_backups root even with overwrite=True
                with self.assertRaisesRegex(SafetyViolationError, "read-only"):
                    send_file_to_handheld(
                        transport,
                        local_path=local_rom,
                        root_id="save_backups",
                        overwrite=True,
                    )

                # Block path traversal, rooted segments, drive prefixes, and reserved Windows names
                for bad_rel in ("..", "snes/../../Windows", "/etc/passwd", r"C:\Windows\System32", "CON", "LPT1"):
                    with self.assertRaises(SafetyViolationError):
                        send_file_to_handheld(
                            transport,
                            local_path=local_rom,
                            root_id="emulation_roms",
                            rel_dir=bad_rel,
                        )

                reserved_local = local_src_dir / "NUL.sfc"
                reserved_local.write_bytes(b"bad")
                with self.assertRaises(SafetyViolationError):
                    send_file_to_handheld(transport, local_path=reserved_local, root_id="inbox")

                # Upload -> directory browse -> overwrite guard -> overwrite=True -> pull SHA-256 roundtrip
                up1 = send_file_to_handheld(
                    transport,
                    local_path=local_rom,
                    root_id="emulation_roms",
                    rel_dir="snes",
                    chunk_size=8192,
                )
                self.assertTrue(up1["ok"])
                self.assertEqual(up1["sha256"], expected_sha)
                self.assertFalse(up1["overwrote"])

                # Second upload without overwrite=True must be rejected
                with self.assertRaisesRegex(SafetyViolationError, "already exists in that folder.*Choose to replace it"):
                    send_file_to_handheld(
                        transport,
                        local_path=local_rom,
                        root_id="emulation_roms",
                        rel_dir="snes",
                        overwrite=False,
                    )

                # Overwrite with updated payload succeeds when overwrite=True
                updated_payload = os.urandom(12_345)
                updated_sha = hashlib.sha256(updated_payload).hexdigest()
                local_rom.write_bytes(updated_payload)
                up2 = send_file_to_handheld(
                    transport,
                    local_path=local_rom,
                    root_id="emulation_roms",
                    rel_dir="snes",
                    overwrite=True,
                )
                self.assertTrue(up2["overwrote"])
                self.assertEqual(up2["sha256"], updated_sha)

                listing = list_remote_directory(transport, root_id="emulation_roms", rel_path="snes")
                self.assertTrue(listing["exists"])
                self.assertEqual([e["name"] for e in listing["entries"]], ["ChronoTrigger.sfc"])
                self.assertEqual(listing["entries"][0]["rel_path"], "snes/ChronoTrigger.sfc")

                pulled_dest = root / "pulled" / "ChronoTrigger.sfc"
                pulled = pull_file_from_handheld(
                    transport,
                    root_id="emulation_roms",
                    rel_path="snes/ChronoTrigger.sfc",
                    local_dest=pulled_dest,
                    chunk_size=4096,
                )
                self.assertTrue(pulled["ok"])
                self.assertEqual(pulled["sha256"], updated_sha)
                self.assertEqual(pulled_dest.read_bytes(), updated_payload)

                # Pulling from read-only save_backups IS allowed while writes remain blocked
                pulled_save = root / "pulled_saves" / "EmuDeckSaves_demo.zip"
                save_dl = pull_file_from_handheld(
                    transport,
                    root_id="save_backups",
                    rel_path="EmuDeckSaves_demo.zip",
                    local_dest=pulled_save,
                )
                self.assertTrue(save_dl["ok"])
                self.assertEqual(pulled_save.read_bytes(), b"READONLY_SAVE_ARCHIVE_BYTES")

            # Enforce 2 GiB SAFETY_SPACE_BUFFER_BYTES before upload on Windows-drive volume roots
            low_space_win_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[
                    {
                        "letter": "D",
                        "root": "D:\\",
                        "fs": "exFAT",
                        "free_bytes": SAFETY_SPACE_BUFFER_BYTES - 1024,
                        "total_bytes": 64 * 1024**3,
                    }
                ],
                backup_root=r"D:\AllyCompanion",
                user_profile=r"C:\Users\Player",
            )
            with (
                mock.patch("ally_companion.features.transfers.discover_environment", return_value=low_space_win_env),
                self.assertRaisesRegex(SafetyViolationError, "Not enough free space on the handheld"),
            ):
                send_file_to_handheld(transport, local_path=local_rom, root_id="inbox")

    def test_restore_rollback_manifest_sha256_verification_and_tamper_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mod_dir = root / "Mods" / "DemoMod"
            mod_dir.mkdir(parents=True)
            f1 = mod_dir / "config.json"
            f2 = mod_dir / "sub" / "script.lua"
            f2.parent.mkdir(parents=True)
            orig_f1 = b'{"difficulty":"normal"}'
            orig_f2 = b"return { speed = 1.0 }\n"
            f1.write_bytes(orig_f1)
            f2.write_bytes(orig_f2)

            manifest_path = record_rollback_manifest(
                root / "Backups",
                "mod_overwrite_DemoMod",
                str(mod_dir),
                [f1, f2],
            )

            # Mutate f1 and delete f2, then restore atomically
            f1.write_bytes(b'{"difficulty":"broken"}')
            f2.unlink()
            res = restore_rollback_manifest(manifest_path)
            self.assertTrue(res["ok"])
            self.assertEqual(res["restored_count"], 2)
            self.assertEqual(f1.read_bytes(), orig_f1)
            self.assertEqual(f2.read_bytes(), orig_f2)

            # Tamper with second backup payload on disk -> two-phase validation must abort BEFORE modifying f1!
            f1.write_bytes(b"SENTINEL_MUST_NOT_CHANGE")
            mdata = json.loads(manifest_path.read_text(encoding="utf-8"))
            second_backup_file = manifest_path.parent / "files" / mdata["entries"][1]["backup_file"]
            second_backup_file.write_bytes(b"TAMPERED_PAYLOAD")
            with self.assertRaisesRegex(SafetyViolationError, "A file in this backup is damaged"):
                restore_rollback_manifest(manifest_path)
            self.assertEqual(f1.read_bytes(), b"SENTINEL_MUST_NOT_CHANGE")

            # Tamper manifest original_path to point at protected C:\Windows -> rejected immediately
            second_backup_file.write_bytes(orig_f2)
            mdata["entries"][0]["original_path"] = r"C:\Windows\System32\drivers\etc\hosts"
            mdata["target"] = ""
            manifest_path.write_text(json.dumps(mdata), encoding="utf-8")
            with self.assertRaises(SafetyViolationError):
                restore_rollback_manifest(manifest_path)

    def test_save_snapshots_ludusavi_parser_mandatory_pre_restore_and_cloud_sync(self) -> None:
        # 1. Structured Ludusavi --api JSON parsing
        ludu_sample = json.dumps({
            "overall": {"totalGames": 2, "totalBytes": 3072},
            "games": {
                "Stardew Valley": {
                    "decision": "Processed",
                    "change": "Different",
                    "files": {
                        "C:/Users/Player/AppData/Roaming/StardewValley/Saves/Farm/Farm": {"bytes": 2048},
                        "C:/Users/Player/AppData/Roaming/StardewValley/Saves/Farm/SaveGameInfo": {"bytes": 512},
                    },
                },
                "Balatro": {
                    "decision": "Processed",
                    "change": "Same",
                    "files": {"C:/Users/Player/AppData/Roaming/Balatro/1/profile.jkr": {"bytes": 512}},
                },
                "EmptyIgnoredGame": {"decision": "Ignored", "files": {}},
            },
        })
        summary = parse_ludusavi_api_output(ludu_sample)
        self.assertEqual(summary["total_games"], 2)
        self.assertEqual(summary["total_bytes"], 3072)
        self.assertEqual(summary["games"][0]["name"], "Stardew Valley")
        self.assertEqual(summary["games"][0]["files"], 2)
        self.assertEqual(summary["games"][0]["bytes"], 2560)

        # 2. Native versioned snapshots + EmuDeck zip + mandatory pre_restore_<stamp> + process guard
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup_root = root / "AllyCompanion"
            stardew_saves = root / "SavesSrc" / "StardewValley"
            emu_root = root / "Emulation"
            emu_saves = emu_root / "saves" / "retroarch" / "saves"
            (stardew_saves / "Farm_001").mkdir(parents=True)
            emu_saves.mkdir(parents=True)

            good_farm = b"<SaveGame><player>Day15</player></SaveGame>"
            good_srm = b"RETROARCH_SRAM_SLOT1"
            (stardew_saves / "Farm_001" / "Farm_001").write_bytes(good_farm)
            (emu_saves / "SuperMetroid.srm").write_bytes(good_srm)

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(root / "Steam"),
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[str(emu_root)],
                volumes=[{"letter": "D", "root": "D:\\", "fs": "exFAT", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3}],
                backup_root=str(backup_root),
                user_profile=str(root / "User"),
            )
            transport = _LocalPythonTransport()

            with mock.patch("ally_companion.features.saves.discover_environment", return_value=fake_env):
                prev_bk = run_save_backup(
                    transport,
                    dry_run=True,
                    force_native=True,
                    extra_save_dirs=[("Stardew Valley", str(stardew_saves))],
                )
                self.assertTrue(prev_bk["ok"])
                self.assertEqual(prev_bk["games_summary"]["total_games"], 2)

                bk = run_save_backup(
                    transport,
                    dry_run=False,
                    force_native=True,
                    extra_save_dirs=[("Stardew Valley", str(stardew_saves))],
                )
                self.assertTrue(bk["ok"])
                native_snap_id = bk["snapshot_id"]
                emu_snap_id = bk["emudeck"]["snapshot_id"]
                self.assertTrue(native_snap_id.startswith("NativeFolders_"))
                self.assertTrue(emu_snap_id.startswith("EmuDeckSaves_"))

                manifest_file = backup_root / "Saves" / native_snap_id / "snapshot_manifest.json"
                self.assertTrue(manifest_file.is_file())

                listed = list_save_snapshots(transport)
                self.assertTrue(listed["ok"])
                snap_ids = {s["snapshot_id"] for s in listed["snapshots"]}
                self.assertIn(native_snap_id, snap_ids)
                self.assertIn(emu_snap_id, snap_ids)
                # Local timezone offset check (never bare UTC 'Z')
                for s in listed["snapshots"]:
                    self.assertFalse(s["created_at"].endswith("Z"), s["created_at"])
                    self.assertRegex(s["created_at"], r"[+-]\d{2}:\d{2}$")

                # Overwrite live saves with newer/broken state
                corrupted_farm = b"<SaveGame><player>CorruptedDay99</player></SaveGame>"
                (stardew_saves / "Farm_001" / "Farm_001").write_bytes(corrupted_farm)
                (emu_saves / "SuperMetroid.srm").write_bytes(b"OVERWRITTEN_SRAM")

                # Block restore if a known game or emulator is currently running
                running_transport = _LocalPythonTransport(ps_stdout="explorer,RetroArch,svchost")
                with self.assertRaisesRegex(SafetyViolationError, "retroarch"):
                    preview_or_restore_save_snapshot(
                        running_transport,
                        snapshot_id=native_snap_id,
                        dry_run=False,
                    )
                self.assertEqual((stardew_saves / "Farm_001" / "Farm_001").read_bytes(), corrupted_farm)

                # Dry-run preview does not mutate disk or create pre_restore yet
                dry_rest = preview_or_restore_save_snapshot(
                    transport,
                    snapshot_id=native_snap_id,
                    dry_run=True,
                )
                self.assertTrue(dry_rest["dry_run"])
                self.assertEqual(dry_rest["total_files"], 1)
                self.assertEqual((stardew_saves / "Farm_001" / "Farm_001").read_bytes(), corrupted_farm)

                # Live restore creates mandatory pre_restore_<stamp> FIRST, then restores original save
                rest_out = preview_or_restore_save_snapshot(
                    transport,
                    snapshot_id=native_snap_id,
                    dry_run=False,
                )
                self.assertTrue(rest_out["ok"])
                pre_id = rest_out["pre_restore_snapshot_id"]
                self.assertTrue(pre_id.startswith("pre_restore_"))
                self.assertEqual((stardew_saves / "Farm_001" / "Farm_001").read_bytes(), good_farm)

                # Verify pre_restore_<stamp> preserved the prior corrupted_farm bytes and has a valid manifest
                pre_manifest_p = backup_root / "Saves" / pre_id / "snapshot_manifest.json"
                self.assertTrue(pre_manifest_p.is_file())
                pre_m = json.loads(pre_manifest_p.read_text(encoding="utf-8"))
                self.assertEqual(pre_m["kind"], "pre_restore")
                pre_saved_file = (
                    backup_root
                    / "Saves"
                    / pre_id
                    / pre_m["folders"][0]["folder_key"]
                    / "Farm_001"
                    / "Farm_001"
                )
                self.assertEqual(pre_saved_file.read_bytes(), corrupted_farm)

                # Also restore EmuDeckSaves_<stamp>.zip cleanly
                emu_rest = preview_or_restore_save_snapshot(
                    transport,
                    snapshot_id=emu_snap_id,
                    dry_run=False,
                )
                self.assertTrue(emu_rest["ok"])
                self.assertEqual((emu_saves / "SuperMetroid.srm").read_bytes(), good_srm)

                # 3. Read-only Cloud Save Sync Health inspection
                remotecache_dir = root / "Steam" / "userdata" / "12345678" / "413150"
                remotecache_dir.mkdir(parents=True)
                (remotecache_dir / "remotecache.vdf").write_text(
                    '"413150"\n{\n\t"ChangeNumber"\t\t"42"\n'
                    '\t"Saves/Farm_001/Farm_001"\n\t{\n\t\t"root"\t\t"0"\n\t\t"syncstate"\t\t"3"\n\t}\n'
                    '\t"Saves/Farm_001/SaveGameInfo"\n\t{\n\t\t"root"\t\t"0"\n\t\t"syncstate"\t\t"1"\n\t}\n}\n',
                    encoding="utf-8",
                )
                cloud = check_cloud_save_sync_health(transport)
                self.assertTrue(cloud["ok"])
                self.assertTrue(cloud["read_only"])
                self.assertEqual(cloud["steam_cloud"]["remotecache_files_scanned"], 1)
                self.assertEqual(cloud["steam_cloud"]["pending_count"], 1)
                self.assertFalse(cloud["steam_cloud"]["all_synced"])
                self.assertEqual(
                    cloud["steam_cloud"]["pending_entries"][0]["sync_label"],
                    "pending_upload",
                )

    def test_orphaned_shader_cache_and_staging_cleaner_strictly_preserves_installed_and_driver_caches(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lib1 = root / "SteamC"
            lib2 = root / "SteamSD"
            backup_root = root / "AllyCompanion"

            # Installed AppIDs: 413150 on lib1, 1091500 on lib2
            for lib, appid, name in (
                (lib1, "413150", "Stardew Valley"),
                (lib2, "1091500", "Cyberpunk 2077"),
            ):
                sa = lib / "steamapps"
                sa.mkdir(parents=True, exist_ok=True)
                (sa / f"appmanifest_{appid}.acf").write_text(
                    f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n\t"name"\t\t"{name}"\n}}\n',
                    encoding="utf-8",
                )

            # Active shader caches (MUST NOT be touched)
            active_sc1 = lib1 / "steamapps" / "shadercache" / "413150"
            active_sc2 = lib1 / "steamapps" / "shadercache" / "1091500"  # installed on lib2, shader on lib1!
            non_numeric_sc = lib1 / "steamapps" / "shadercache" / "vulkan_shared"
            for p in (active_sc1, active_sc2, non_numeric_sc):
                p.mkdir(parents=True)
                (p / "pipeline.cache").write_bytes(b"KEEP_ACTIVE_SHADER")

            # Orphaned uninstalled Steam AppID shader caches (SHOULD be cleaned)
            orphan1 = lib1 / "steamapps" / "shadercache" / "888888"
            orphan2 = lib2 / "steamapps" / "shadercache" / "777777"
            orphan1.mkdir(parents=True)
            orphan2.mkdir(parents=True)
            (orphan1 / "foz.bin").write_bytes(b"A" * 1500)
            (orphan2 / "foz.bin").write_bytes(b"B" * 2500)
            # Shortcuts to games from outside Steam have no manifest, and an empty folder frees nothing.
            shortcut = lib1 / "steamapps" / "shadercache" / "2900000001"
            empty = lib1 / "steamapps" / "shadercache" / "666666"
            shortcut.mkdir()
            empty.mkdir()
            (shortcut / "foz.bin").write_bytes(b"IN_USE")

            # Companion .ally_staging: one expired (30h old), one fresh (just created)
            expired_stage = backup_root / ".ally_staging" / "upload_expired_01"
            fresh_stage = backup_root / ".ally_staging" / "upload_fresh_02"
            expired_stage.mkdir(parents=True)
            fresh_stage.mkdir(parents=True)
            (expired_stage / "chunk.part").write_bytes(b"C" * 1000)
            (fresh_stage / "chunk.part").write_bytes(b"D" * 1000)
            old_ts = time.time() - (30 * 3600)
            os.utime(expired_stage, (old_ts, old_ts))

            # Simulated GPU driver & OS caches that MUST NEVER be scanned or touched
            amd_dxcache = root / "AppData" / "Local" / "AMD" / "DxCache"
            amd_dxccache = root / "AppData" / "Local" / "AMD" / "DxcCache"
            d3dscache = root / "AppData" / "Local" / "D3DSCache"
            for drv_dir in (amd_dxcache, amd_dxccache, d3dscache):
                drv_dir.mkdir(parents=True)
                (drv_dir / "driver_shader.bin").write_bytes(b"CRITICAL_GPU_DRIVER_CACHE")

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(lib1),
                steam_libraries=[str(lib1), str(lib2)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[],
                backup_root=str(backup_root),
                user_profile=str(root / "User"),
            )
            transport = _LocalPythonTransport()

            with mock.patch("ally_companion.features.cleaner.discover_environment", return_value=fake_env):
                preview = preview_or_clean_orphaned_caches(
                    transport,
                    dry_run=True,
                    staging_max_age_hours=24,
                )
                self.assertTrue(preview["ok"])
                self.assertTrue(preview["dry_run"])
                self.assertEqual(preview["reclaimable_bytes"], 1500 + 2500 + 1000)
                self.assertEqual(len(preview["items"]), 3)
                # Dry-run deleted nothing
                self.assertTrue(orphan1.is_dir())
                self.assertTrue(orphan2.is_dir())
                self.assertTrue(expired_stage.is_dir())

                # Only what was listed is deleted.
                unseen = preview_or_clean_orphaned_caches(transport, dry_run=False, only_paths=["somewhere else"])
                self.assertEqual((unseen["ok"], unseen["removed_count"], unseen["items"]), (True, 0, []))
                self.assertTrue(orphan1.is_dir() and orphan2.is_dir() and expired_stage.is_dir())

                cleaned = preview_or_clean_orphaned_caches(
                    transport,
                    dry_run=False,
                    staging_max_age_hours=24,
                    only_paths=[item["path"] for item in preview["items"]],
                )
                self.assertTrue(cleaned["ok"])
                self.assertFalse(cleaned["dry_run"])
                self.assertEqual(cleaned["removed_count"], 3)
                self.assertEqual(cleaned["freed_bytes"], 5000)

            # Orphaned items removed
            self.assertFalse(orphan1.exists())
            self.assertFalse(orphan2.exists())
            self.assertFalse(expired_stage.exists())

            # Installed AppIDs (including cross-library 1091500!), non-numeric folder, fresh staging, and ALL driver caches untouched
            self.assertTrue((shortcut / "foz.bin").is_file())
            self.assertTrue((active_sc1 / "pipeline.cache").is_file())
            self.assertTrue((active_sc2 / "pipeline.cache").is_file())
            self.assertTrue((non_numeric_sc / "pipeline.cache").is_file())
            self.assertTrue((fresh_stage / "chunk.part").is_file())
            for drv_dir in (amd_dxcache, amd_dxccache, d3dscache):
                self.assertEqual((drv_dir / "driver_shader.bin").read_bytes(), b"CRITICAL_GPU_DRIVER_CACHE")

    def test_async_steam_move_cancellation_cleans_up_partial_destination(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam_c = root / "SteamC"
            sd_lib = root / "SD" / "SteamLibrary"
            sa_c = steam_c / "steamapps"
            game_c = sa_c / "common" / "SlowCopyGame"
            game_c.mkdir(parents=True)
            for i in range(6):
                (game_c / f"chunk_{i}.bin").write_bytes(b"Z" * 2048)
            acf_c = sa_c / "appmanifest_555555.acf"
            acf_c.write_text(
                '"AppState"\n{\n\t"appid"\t\t"555555"\n\t"name"\t\t"SlowCopyGame"\n'
                '\t"installdir"\t\t"SlowCopyGame"\n\t"SizeOnDisk"\t\t"12288"\n}\n',
                encoding="utf-8",
            )
            vdf_file = sa_c / "libraryfolders.vdf"
            vdf_file.write_text(
                '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"'
                + str(steam_c)
                + '"\n\t\t"apps"\n\t\t{\n\t\t\t"555555"\t\t"12288"\n\t\t}\n\t}\n}\n',
                encoding="utf-8",
            )
            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(steam_c),
                steam_libraries=[str(steam_c)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[
                    {"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 100 * 1024**3, "total_bytes": 500 * 1024**3},
                    {"letter": "D", "root": "D:\\", "fs": "exFAT", "free_bytes": 100 * 1024**3, "total_bytes": 256 * 1024**3},
                ],
                backup_root=str(root / "AllyCompanion"),
                user_profile=str(root / "User"),
            )
            transport = _LocalPythonTransport()
            orig_py = transport.run_python
            copy_started = threading.Event()

            def _slow_move_run_py(script: str, timeout: int = 30) -> CommandResult:
                sd_posix = sd_lib.as_posix()
                mapped = (
                    script.replace("D:\\\\SteamLibrary\\\\", f"{sd_posix}/")
                    .replace("D:\\\\SteamLibrary", sd_posix)
                )
                if "cancel_flag =" in mapped and "shutil.copy2(sp," in mapped:
                    mapped = mapped.replace(
                        "shutil.copy2(sp, os.path.join(target_sub, f))",
                        "shutil.copy2(sp, os.path.join(target_sub, f)); time.sleep(0.25)",
                    )
                    copy_started.set()
                return orig_py(mapped, timeout=timeout)

            orig_list = list_installed_games

            def _list_c(*args: Any, **kwargs: Any) -> dict:
                d = orig_list(*args, **kwargs)
                for g in d["games"]:
                    g["drive"] = "C"
                return d

            jm = JobManager()
            with (
                mock.patch("ally_companion.features.storage.discover_environment", return_value=fake_env),
                mock.patch("ally_companion.features.storage.detect_hardware_profile", return_value=_mock_hardware()),
                mock.patch("ally_companion.features.storage._validate_target_path_allow_posix", side_effect=lambda p: str(sd_lib) if p == r"D:\SteamLibrary" else p),
                mock.patch("ally_companion.features.storage.list_installed_games", side_effect=_list_c),
                mock.patch.object(transport, "run_python", side_effect=_slow_move_run_py),
                jm.subscription() as cancel_q,
            ):
                job = jm.submit(
                    "steam_move_cancel",
                    lambda rep: run_steam_move_with_progress(
                        transport,
                        appid="555555",
                        dest_drive_letter="D",
                        progress=rep,
                        poll_interval_seconds=0.05,
                    ),
                )
                self.assertTrue(copy_started.wait(timeout=30))
                time.sleep(0.10)
                self.assertTrue(jm.cancel(job.job_id))
                while True:
                    ev = cancel_q.get(timeout=30)
                    if ev["job_id"] == job.job_id and ev["event"] in ("completed", "failed", "cancelled"):
                        self.assertEqual(ev["event"], "cancelled")
                        break

            # Source game untouched and partial destination cleaned up
            self.assertEqual(len(list(game_c.glob("chunk_*.bin"))), 6)
            self.assertTrue(acf_c.is_file())
            self.assertFalse((sd_lib / "steamapps" / "common" / "SlowCopyGame").exists())
            self.assertFalse((sd_lib / "steamapps" / "appmanifest_555555.acf").exists())


    def test_pull_precheck_fail_closed_saves_junctions_dedup_partial_rollback_and_storage_edges(self) -> None:
        # 1. pull_file_from_handheld MUST fail closed when remote Python precheck fails on a Windows path
        class _FailPrecheckTransport(_LocalPythonTransport):
            def __init__(self) -> None:
                super().__init__()
                self.download_called = False

            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                if "real_src = os.path.normcase" in script:
                    return CommandResult(1, "", "Remote precheck timed out")
                return super().run_python(script, timeout=timeout)

            def download_file(self, remote_win_path: str, local_path: str | Path, **kwargs: Any) -> dict:
                self.download_called = True
                return {"ok": True, "bytes": 0, "sha256": ""}

        win_env = DiscoveredEnvironment(
            username="Player",
            steam_path="",
            steam_libraries=[],
            xbox_roots=[],
            emulation_roots=[],
            volumes=[{"letter": "D", "root": "D:\\", "fs": "NTFS", "free_bytes": 50 * 1024**3, "total_bytes": 128 * 1024**3}],
            backup_root=r"D:\AllyCompanion",
            user_profile=r"C:\Users\Player",
        )
        fail_tx = _FailPrecheckTransport()
        with (
            mock.patch("ally_companion.features.transfers.discover_environment", return_value=win_env),
            self.assertRaises(SafetyViolationError),
        ):
            pull_file_from_handheld(
                fail_tx,
                root_id="inbox",
                rel_path="secret.zip",
                local_dest=Path(tempfile.gettempdir()) / "should_not_exist_dl.zip",
            )
        self.assertFalse(fail_tx.download_called)

        # 2. Native save backup deduplicates nested Saved Games vs Saved Games\CD Projekt Red\Cyberpunk 2077,
        # blocks NTFS junctions (st_file_attributes & 0x400 with islink=False), and rolls back partial os.replace failure
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_prof = root / "User"
            backup_root = root / "AllyCompanion"
            cp_saves = user_prof / "Saved Games" / "CD Projekt Red" / "Cyberpunk 2077" / "ManualSave-1"
            other_saves = user_prof / "Saved Games" / "HadesII"
            cp_saves.mkdir(parents=True)
            other_saves.mkdir(parents=True)
            (cp_saves / "sav.dat").write_bytes(b"CP2077_SAVE_PAYLOAD")
            (other_saves / "profile1.sav").write_bytes(b"HADES2_SAVE_PAYLOAD")

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "D", "root": "D:\\", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3}],
                backup_root=str(backup_root),
                user_profile=str(user_prof),
            )
            tx = _LocalPythonTransport()
            orig_run_py = tx.run_python

            def _user_env_run_py(script: str, timeout: int = 30) -> CommandResult:
                injected = (
                    f"import os\nos.environ['USERPROFILE'] = {json.dumps(str(user_prof))}\n"
                    f"os.environ['APPDATA'] = {json.dumps(str(user_prof / 'AppData' / 'Roaming'))}\n"
                    f"os.environ['LOCALAPPDATA'] = {json.dumps(str(user_prof / 'AppData' / 'Local'))}\n"
                    + script
                )
                return orig_run_py(injected, timeout=timeout)

            with (
                mock.patch("ally_companion.features.saves.discover_environment", return_value=fake_env),
                mock.patch.object(tx, "run_python", side_effect=_user_env_run_py),
            ):
                bk = run_save_backup(tx, dry_run=False, force_native=True)
                self.assertTrue(bk["ok"], bk)
                # Saved Games includes both files ONCE (never double-backed-up via Cyberpunk 2077 child candidate!)
                self.assertEqual(bk["games_summary"]["total_games"], 1)
                self.assertEqual(bk["games_summary"]["games"][0]["files"], 2)
                snap_id = bk["snapshot_id"]

                # Reject drive-relative and backslash-rooted target_overrides in save restore
                for bad_dest in (r"C:Windows\System32", r"\Windows\System32", "//192.0.2.99/share/Saves"):
                    with self.assertRaises(SafetyViolationError):
                        preview_or_restore_save_snapshot(
                            tx,
                            snapshot_id=snap_id,
                            target_overrides={"Saved Games": bad_dest},
                            dry_run=True,
                        )

                # Simulate Windows NTFS junction (islink=False, lstat().st_file_attributes = 0x400) on Saved Games
                def _junction_run_py(script: str, timeout: int = 30) -> CommandResult:
                    hook = (
                        "import os as _os\n"
                        "_orig_lstat = _os.lstat\n"
                        "def _clean_jp(v):\n"
                        "    s = str(v)\n"
                        "    if s.startswith(('\\\\\\\\?\\\\', '//?/')):\n"
                        "        s = s[4:]\n"
                        "    return _os.path.normcase(_os.path.abspath(s)).rstrip('\\\\/')\n"
                        f"_target_j = _clean_jp({json.dumps(str(user_prof / 'Saved Games'))})\n"
                        "class _FakeJunctionStat:\n"
                        "    def __init__(self, st):\n"
                        "        self._st = st\n"
                        "        self.st_file_attributes = 0x400\n"
                        "    def __getattr__(self, k):\n"
                        "        return getattr(self._st, k)\n"
                        "def _hook_lstat(p, *a, **kw):\n"
                        "    st = _orig_lstat(p, *a, **kw)\n"
                        "    if _clean_jp(p) == _target_j:\n"
                        "        return _FakeJunctionStat(st)\n"
                        "    return st\n"
                        "_os.lstat = _hook_lstat\n"
                    )
                    return _user_env_run_py(hook + script, timeout=timeout)

                with (
                    mock.patch.object(tx, "run_python", side_effect=_junction_run_py),
                    self.assertRaisesRegex(SafetyViolationError, "is a link to another place"),
                ):
                    preview_or_restore_save_snapshot(tx, snapshot_id=snap_id, dry_run=True)

                # Simulate partial os.replace failure on 2nd file: 1st file MUST roll back, zero .tmp leaked, pre_restore_ surfaced!
                (cp_saves / "sav.dat").write_bytes(b"MODIFIED_BEFORE_FAIL_1")
                (other_saves / "profile1.sav").write_bytes(b"MODIFIED_BEFORE_FAIL_2")

                def _partial_replace_fail_py(script: str, timeout: int = 30) -> CommandResult:
                    if "staged_swaps.append" in script:
                        hook = (
                            "import os as _os\n"
                            "_orig_replace = _os.replace\n"
                            "_swap_calls = [0]\n"
                            "def _failing_replace(src, dst):\n"
                            "    if '.ally_restore.' in str(src):\n"
                            "        _swap_calls[0] += 1\n"
                            "        if _swap_calls[0] == 2:\n"
                            "            raise OSError('Simulated mid-batch lock error on 2nd save file')\n"
                            "    return _orig_replace(src, dst)\n"
                            "_os.replace = _failing_replace\n"
                        )
                        return _user_env_run_py(hook + script, timeout=timeout)
                    return _user_env_run_py(script, timeout=timeout)

                with (
                    mock.patch.object(tx, "run_python", side_effect=_partial_replace_fail_py),
                    self.assertRaisesRegex(SafetyViolationError, "pre_restore_"),
                ):
                    preview_or_restore_save_snapshot(tx, snapshot_id=snap_id, dry_run=False)

                self.assertEqual((cp_saves / "sav.dat").read_bytes(), b"MODIFIED_BEFORE_FAIL_1")
                self.assertEqual((other_saves / "profile1.sav").read_bytes(), b"MODIFIED_BEFORE_FAIL_2")
                leaked_tmps = list((user_prof / "Saved Games").rglob(".ally_restore.*.tmp"))
                self.assertEqual(leaked_tmps, [])

        # 3. request_graceful_steam_shutdown checks steamservice, empty steam_path fails closed,
        # and run_steam_move_with_progress honors committed ok: True even if late cancel arrives
        shut_tx = _LocalPythonTransport(
            ps_stdout=json.dumps({"ok": True, "already_closed": True, "closed": True, "elapsed_seconds": 0.0, "remaining_processes": []})
        )
        request_graceful_steam_shutdown(shut_tx, wait_seconds=5)
        self.assertIn("steam,steamwebhelper,steamservice", shut_tx.ps_scripts[0])

        with tempfile.TemporaryDirectory() as tmp_arch:
            ar_root = Path(tmp_arch)
            arch_d = ar_root / "SteamArchive"
            (arch_d / "steamapps" / "common" / "MiniGame").mkdir(parents=True)
            (arch_d / "steamapps" / "common" / "MiniGame" / "g.bin").write_bytes(b"DATA")
            (arch_d / "steamapps" / "appmanifest_12345.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"12345"\n\t"name"\t\t"MiniGame"\n\t"installdir"\t\t"MiniGame"\n}\n',
                encoding="utf-8",
            )
            no_steam_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[
                    {"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3},
                    {"letter": "D", "root": "D:\\", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3},
                ],
                backup_root=str(ar_root / "AllyCompanion"),
                user_profile=str(ar_root / "User"),
            )
            no_steam_tx = _LocalPythonTransport()
            no_steam_inv = {
                "steam_path": "",
                "steam_libraries": [],
                "volumes": no_steam_env.volumes,
                "games": [
                    {
                        "id": "12345",
                        "name": "MiniGame",
                        "store": "steam_archived",
                        "drive": "D",
                        "library": str(arch_d),
                        "installdir": "MiniGame",
                        "install_dir": str(arch_d / "steamapps" / "common" / "MiniGame"),
                        "acf_path": str(arch_d / "steamapps" / "appmanifest_12345.acf"),
                        "size_bytes": 4,
                    }
                ],
            }
            with (
                mock.patch("ally_companion.features.storage.discover_environment", return_value=no_steam_env),
                mock.patch("ally_companion.features.storage.list_installed_games", return_value=no_steam_inv),
                mock.patch("ally_companion.features.storage.detect_hardware_profile", return_value=_mock_hardware()),
                self.assertRaisesRegex(SafetyViolationError, "Steam's list of game folders was not found"),
            ):
                preview_or_restore_archived_game(
                    no_steam_tx,
                    appid="12345",
                    dest_drive_letter="C",
                    dry_run=False,
                    dest_library_override=str(ar_root / "DestSteam"),
                )
            self.assertTrue((arch_d / "steamapps" / "common" / "MiniGame" / "g.bin").is_file())

    def test_ludusavi_latest_save_snapshot_preview_running_guard_and_restore(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup_root = root / "AllyCompanion"
            saves_dir = backup_root / "Saves"
            user_prof = root / "User"
            live_save_dir = user_prof / "Saved Games" / "Hades"
            live_save_dir.mkdir(parents=True)
            saves_dir.mkdir(parents=True)

            live_save_file = live_save_dir / "Profile1.sav"
            live_save_file.write_bytes(b"CURRENT_LIVE_HADES_SAVE")
            restored_bytes = b"LUDUSAVI_BACKED_UP_HADES_SAVE_V2"

            (saves_dir / "Hades").mkdir(parents=True, exist_ok=True)
            (saves_dir / "Hades" / "mapping.yaml").write_text("name: Hades\n", encoding="utf-8")
            fake_bin = root / "fake_bin"
            fake_bin.mkdir(parents=True, exist_ok=True)
            fake_ludusavi_py = fake_bin / ("_ludusavi_shim.py" if os.name == "nt" else "ludusavi")
            fake_ludusavi_py.write_text(
                f"#!{sys.executable}\n"
                "import json, pathlib, sys\n"
                f"target = pathlib.Path({json.dumps(str(live_save_file))})\n"
                f"payload = {restored_bytes!r}\n"
                "if '--preview' in sys.argv:\n"
                "    print(json.dumps({\n"
                "        'overall': {'totalGames': 1, 'totalBytes': len(payload)},\n"
                "        'games': {'Hades': {'decision': 'Processed', 'files': {str(target): {'bytes': len(payload)}}}},\n"
                "    }))\n"
                "    sys.exit(0)\n"
                "if '--force' in sys.argv:\n"
                "    target.parent.mkdir(parents=True, exist_ok=True)\n"
                "    target.write_bytes(payload)\n"
                "    print(json.dumps({'overall': {'totalGames': 1, 'totalBytes': len(payload)}, 'games': {'Hades': {}}}))\n"
                "    sys.exit(0)\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            if os.name == "nt":
                (fake_bin / "ludusavi.cmd").write_text(
                    f'@"{sys.executable}" "{fake_ludusavi_py}" %*\r\n',
                    encoding="utf-8",
                )
            else:
                fake_ludusavi_py.chmod(0o755)

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[
                    {"letter": "D", "root": "D:\\", "fs": "NTFS", "free_bytes": 50 * 1024**3, "total_bytes": 256 * 1024**3},
                ],
                backup_root=str(backup_root),
                user_profile=str(user_prof),
            )

            path_env = {"PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"}
            tx_running = _LocalPythonTransport(ps_stdout="explorer,Hades", extra_env=path_env)
            tx_idle = _LocalPythonTransport(ps_stdout="explorer", extra_env=path_env)

            with mock.patch("ally_companion.features.saves.discover_environment", return_value=fake_env):
                snaps = list_save_snapshots(tx_idle)
                snap_ids = [s["snapshot_id"] for s in snaps["snapshots"]]
                self.assertIn("ludusavi_latest", snap_ids)

                # 1. Running game process must block ludusavi_latest restore
                with self.assertRaisesRegex(SafetyViolationError, "is running"):
                    preview_or_restore_save_snapshot(tx_running, snapshot_id="ludusavi_latest", dry_run=True)

                # 2. Dry-run preview returns target metadata without touching live save
                prev = preview_or_restore_save_snapshot(tx_idle, snapshot_id="ludusavi_latest", dry_run=True)
                self.assertTrue(prev["ok"])
                self.assertTrue(prev["dry_run"])
                self.assertEqual(prev["engine"], "ludusavi")
                self.assertEqual(prev["total_files"], 1)
                self.assertEqual(live_save_file.read_bytes(), b"CURRENT_LIVE_HADES_SAVE")

                # 3. Live restore creates mandatory pre_restore_<stamp> safety backup before invoking ludusavi --force
                rest = preview_or_restore_save_snapshot(tx_idle, snapshot_id="ludusavi_latest", dry_run=False)
                self.assertTrue(rest["ok"])
                self.assertFalse(rest["dry_run"])
                self.assertEqual(rest["restored_files"], 1)
                pre_id = rest["pre_restore_snapshot_id"]
                self.assertTrue(pre_id.startswith("pre_restore_"))
                self.assertTrue((saves_dir / pre_id / "snapshot_manifest.json").is_file())
                self.assertEqual(live_save_file.read_bytes(), restored_bytes)

                # Pre-restore snapshot contains the prior live save bytes
                pre_files = list((saves_dir / pre_id).rglob("Profile1.sav"))
                self.assertEqual(len(pre_files), 1)
                self.assertEqual(pre_files[0].read_bytes(), b"CURRENT_LIVE_HADES_SAVE")

    def test_round3_drive_root_cleaner_ntfs_junctions_ludusavi_multiroot_and_rollback_ancestors(self) -> None:
        import shutil

        from ally_companion.features.cleaner import (
            _validate_shadercache_library_root,
            preview_or_clean_orphaned_caches,
        )
        from ally_companion.safety import record_rollback_manifest, restore_rollback_manifest

        # 1. Drive-root Steam library (e.g. D:\) must pass shadercache root validation while C:\Windows stays blocked
        self.assertEqual(_validate_shadercache_library_root("D:\\"), "D:\\")
        self.assertEqual(_validate_shadercache_library_root("E:"), "E:\\")
        with self.assertRaises(SafetyViolationError):
            _validate_shadercache_library_root(r"C:\Windows")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam_lib = root / "DriveRootSim"
            sc_dir = steam_lib / "steamapps" / "shadercache"
            (steam_lib / "steamapps").mkdir(parents=True)
            (steam_lib / "steamapps" / "appmanifest_413150.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"413150"\n}\n',
                encoding="utf-8",
            )
            (sc_dir / "413150").mkdir(parents=True)
            (sc_dir / "413150" / "keep.foz").write_bytes(b"INSTALLED_CACHE")
            (sc_dir / "999888").mkdir(parents=True)
            (sc_dir / "999888" / "orphan.foz").write_bytes(b"ORPHAN_CACHE_BYTES")

            # Simulated Windows NTFS junction directories (os.path.islink == False, st_file_attributes & 0x400)
            ext_target = root / "ExternalUserShaderStore"
            ext_target.mkdir(parents=True)
            ext_sentinel = ext_target / "precious_external.bin"
            ext_sentinel.write_bytes(b"DO_NOT_DELETE_JUNCTION_TARGET")

            junction_sc = sc_dir / "777666"
            junction_sc.mkdir(parents=True)
            (junction_sc / "inside_junction.bin").write_bytes(b"SIMULATED_JUNCTION_VIEW")

            backup_root = root / "AllyCompanion"
            staging_dir = backup_root / ".ally_staging"
            junction_stg = staging_dir / "old_junction_stage"
            junction_stg.mkdir(parents=True)
            (junction_stg / "meta.json").write_text(
                json.dumps({"created_at_epoch": 1000.0}),
                encoding="utf-8",
            )
            real_expired_stg = staging_dir / "real_expired_stage"
            real_expired_stg.mkdir(parents=True)
            (real_expired_stg / "meta.json").write_text(
                json.dumps({"created_at_epoch": 1000.0}),
                encoding="utf-8",
            )
            (real_expired_stg / "stale.tmp").write_bytes(b"STALE_STAGE")

            class _JunctionSimCleanerTransport:
                mode_name = "local_handheld"
                target_label = "Cleaner Junction Sim"

                def probe(self) -> dict[str, Any]:
                    return {"ok": True}

                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    return CommandResult(0, "", "")

                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    shim = (
                        "import os as _os\n"
                        "def _clean_jp(v):\n"
                        "    s = str(v)\n"
                        "    if s.startswith(('\\\\\\\\?\\\\', '//?/')):\n"
                        "        s = s[4:]\n"
                        "    return _os.path.normcase(_os.path.abspath(s)).rstrip('\\\\/')\n"
                        f"_jpaths = {{_clean_jp({json.dumps(str(junction_sc))}), _clean_jp({json.dumps(str(junction_stg))})}}\n"
                        "_real_lstat = _os.lstat\n"
                        "class _FakeJunctionStat:\n"
                        "    def __init__(self, st):\n"
                        "        self._st = st\n"
                        "        self.st_file_attributes = 0x410\n"
                        "    def __getattr__(self, k):\n"
                        "        return getattr(self._st, k)\n"
                        "def _patched_lstat(p, *a, **kw):\n"
                        "    st = _real_lstat(p, *a, **kw)\n"
                        "    if _clean_jp(p) in _jpaths:\n"
                        "        return _FakeJunctionStat(st)\n"
                        "    return st\n"
                        "_os.lstat = _patched_lstat\n"
                    )
                    proc = subprocess.run(
                        [sys.executable, "-X", "utf8", "-u", "-"],
                        input=shim + script,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=timeout,
                        check=False,
                    )
                    return CommandResult(proc.returncode, proc.stdout, proc.stderr)

            clean_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(steam_lib),
                steam_libraries=["D:\\", str(steam_lib)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "D", "root": "D:\\", "fs": "NTFS", "free_bytes": 40 * 1024**3, "total_bytes": 128 * 1024**3}],
                backup_root=str(backup_root),
                user_profile=str(root / "User"),
            )
            with mock.patch("ally_companion.features.cleaner.discover_environment", return_value=clean_env):
                clean_out = preview_or_clean_orphaned_caches(
                    _JunctionSimCleanerTransport(),  # type: ignore[arg-type]
                    dry_run=False,
                )
            self.assertTrue(clean_out["ok"])
            self.assertEqual(clean_out["removed_count"], 2)
            self.assertTrue((sc_dir / "413150" / "keep.foz").is_file())
            self.assertFalse((sc_dir / "999888").exists())
            self.assertFalse(real_expired_stg.exists())
            # Simulated 0x400 NTFS junctions MUST remain untouched!
            self.assertTrue((junction_sc / "inside_junction.bin").is_file())
            self.assertTrue(junction_stg.is_dir())
            self.assertEqual(ext_sentinel.read_bytes(), b"DO_NOT_DELETE_JUNCTION_TARGET")

            # 2. restore_rollback_manifest(target_override=None) must block symlinked and 0x400-junctioned ancestor directories
            game_mods = root / "Game" / "Mods"
            sub_dir = game_mods / "SubFolder"
            sub_dir.mkdir(parents=True)
            mod_dll = sub_dir / "mod.dll"
            mod_dll.write_bytes(b"ORIGINAL_MOD_V1")
            rb_manifest = record_rollback_manifest(
                root / "RollbackStore",
                "mod_overwrite_Test",
                str(game_mods),
                [mod_dll],
            )
            outside_dir = root / "OutsideProtectedSim"
            outside_dir.mkdir(parents=True)

            # (a) Replace ancestor directory with a symlink pointing outside manifest_target
            shutil.rmtree(sub_dir)
            os.symlink(outside_dir, sub_dir)
            with self.assertRaises(SafetyViolationError):
                restore_rollback_manifest(rb_manifest)
            self.assertFalse((outside_dir / "mod.dll").exists())

            # (b) Replace with real directory, but simulate Windows NTFS junction (0x400, islink=False) on ancestor
            os.unlink(sub_dir)
            sub_dir.mkdir(parents=True)
            real_lstat = os.lstat

            class _FakeWinJunctionStat:
                def __init__(self, base_st: os.stat_result) -> None:
                    self._st = base_st
                    self.st_file_attributes = 0x410

                def __getattr__(self, item: str) -> Any:
                    return getattr(self._st, item)

            def _mock_junction_lstat(p: Any, *args: Any, **kwargs: Any) -> Any:
                st = real_lstat(p, *args, **kwargs)
                raw_s = str(p).removeprefix("\\\\?\\")
                if os.path.normcase(os.path.abspath(raw_s)) == os.path.normcase(os.path.abspath(str(sub_dir))):
                    return _FakeWinJunctionStat(st)
                return st

            with (
                mock.patch("ally_companion.safety.os.lstat", side_effect=_mock_junction_lstat),
                self.assertRaises(SafetyViolationError),
            ):
                restore_rollback_manifest(rb_manifest)

            # 3. ludusavi_latest must reject target_overrides AND partition multi-root games without colliding identical basenames
            saves_dir = backup_root / "Saves"
            (saves_dir / "MultiRootRPG").mkdir(parents=True, exist_ok=True)
            (saves_dir / "MultiRootRPG" / "mapping.yaml").write_text("name: MultiRootRPG\n", encoding="utf-8")
            (saves_dir / "MultiRootRPG" / "drive-C" / "slot1.sav").parent.mkdir(parents=True, exist_ok=True)
            (saves_dir / "MultiRootRPG" / "drive-C" / "slot1.sav").write_bytes(b"NEW_ROOT_A_SAVE")
            (saves_dir / "MultiRootRPG" / "drive-D" / "slot1.sav").parent.mkdir(parents=True, exist_ok=True)
            (saves_dir / "MultiRootRPG" / "drive-D" / "slot1.sav").write_bytes(b"NEW_ROOT_B_SAVE")

            root_a_save = root / "DriveC_Saves" / "MultiRootRPG" / "slot1.sav"
            ext_b_tmp = Path(tempfile.mkdtemp(prefix="ally_ludu_multiroot_"))
            root_b_save = ext_b_tmp / "DriveD_Saves" / "MultiRootRPG" / "slot1.sav"
            root_a_save.parent.mkdir(parents=True, exist_ok=True)
            root_b_save.parent.mkdir(parents=True, exist_ok=True)
            try:
                root_a_save.write_bytes(b"LIVE_ORIG_ROOT_A")
                root_b_save.write_bytes(b"LIVE_ORIG_ROOT_B")
                override_dir = root / "FakeOverrideDir"
                override_dir.mkdir(parents=True, exist_ok=True)
                (override_dir / "slot1.sav").write_bytes(b"UNRELATED_OVERRIDE_FILE")

                fake_bin = root / "ludu_bin"
                fake_bin.mkdir(parents=True, exist_ok=True)
                fake_ludu_py = fake_bin / ("_ludu_multi.py" if os.name == "nt" else "ludusavi")
                fake_ludu_py.write_text(
                    f"#!{sys.executable}\n"
                    "import json, pathlib, sys\n"
                    f"fa = pathlib.Path({json.dumps(str(root_a_save))})\n"
                    f"fb = pathlib.Path({json.dumps(str(root_b_save))})\n"
                    "if '--preview' in sys.argv:\n"
                    "    print(json.dumps({\n"
                    "        'overall': {'totalGames': 1, 'totalBytes': 30},\n"
                    "        'games': {'MultiRootRPG': {'decision': 'Processed', 'files': {\n"
                    "            str(fa): {'bytes': 15},\n"
                    "            str(fb): {'bytes': 15},\n"
                    "        }}},\n"
                    "    }))\n"
                    "    sys.exit(0)\n"
                    "if '--force' in sys.argv:\n"
                    "    fa.write_bytes(b'NEW_ROOT_A_SAVE')\n"
                    "    fb.write_bytes(b'NEW_ROOT_B_SAVE')\n"
                    "    print(json.dumps({'overall': {'totalGames': 1, 'totalBytes': 30}, 'games': {'MultiRootRPG': {}}}))\n"
                    "    sys.exit(0)\n"
                    "sys.exit(1)\n",
                    encoding="utf-8",
                )
                if os.name == "nt":
                    (fake_bin / "ludusavi.cmd").write_text(
                        f'@"{sys.executable}" "{fake_ludu_py}" %*\r\n',
                        encoding="utf-8",
                    )
                else:
                    fake_ludu_py.chmod(0o755)
                tx_multi = _LocalPythonTransport(
                    ps_stdout="explorer",
                    extra_env={"PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}"},
                )

                with mock.patch("ally_companion.features.saves.discover_environment", return_value=clean_env):
                    # Verify non-zero file_count in list_save_snapshots
                    listed = list_save_snapshots(tx_multi)
                    ludu_entry = next(s for s in listed["snapshots"] if s["snapshot_id"] == "ludusavi_latest")
                    self.assertEqual(ludu_entry["file_count"], 2)

                    # Reject non-empty target_overrides for ludusavi_latest
                    for dr_flag in (True, False):
                        with self.assertRaisesRegex(SafetyViolationError, "another place can't be chosen"):
                            preview_or_restore_save_snapshot(
                                tx_multi,
                                snapshot_id="ludusavi_latest",
                                dry_run=dr_flag,
                                target_overrides={"MultiRootRPG": str(override_dir)},
                            )
                    self.assertEqual(root_a_save.read_bytes(), b"LIVE_ORIG_ROOT_A")
                    self.assertEqual(root_b_save.read_bytes(), b"LIVE_ORIG_ROOT_B")

                    # Execute live multi-root ludusavi_latest restore
                    rest_out = preview_or_restore_save_snapshot(
                        tx_multi,
                        snapshot_id="ludusavi_latest",
                        dry_run=False,
                    )
                    self.assertTrue(rest_out["ok"])
                    self.assertEqual(root_a_save.read_bytes(), b"NEW_ROOT_A_SAVE")
                    self.assertEqual(root_b_save.read_bytes(), b"NEW_ROOT_B_SAVE")

                    pre_snap_id = rest_out["pre_restore_snapshot_id"]
                    pre_manifest = json.loads(
                        (saves_dir / pre_snap_id / "snapshot_manifest.json").read_text(encoding="utf-8")
                    )
                    self.assertEqual(len(pre_manifest["folders"]), 2)
                    saved_payloads = {
                        (saves_dir / pre_snap_id / fm["folder_key"] / "slot1.sav").read_bytes()
                        for fm in pre_manifest["folders"]
                    }
                    self.assertEqual(saved_payloads, {b"LIVE_ORIG_ROOT_A", b"LIVE_ORIG_ROOT_B"})

                    # Restoring the pre_restore_<stamp> snapshot restores both distinct roots accurately
                    undo_res = preview_or_restore_save_snapshot(
                        tx_multi,
                        snapshot_id=pre_snap_id,
                        dry_run=False,
                    )
                    self.assertTrue(undo_res["ok"])
                    self.assertEqual(root_a_save.read_bytes(), b"LIVE_ORIG_ROOT_A")
                    self.assertEqual(root_b_save.read_bytes(), b"LIVE_ORIG_ROOT_B")
            finally:
                shutil.rmtree(ext_b_tmp, ignore_errors=True)

    def test_round4_preexisting_dest_cancel_race_drive_root_steam_lib_ads_saves_and_readonly_save_swap(self) -> None:
        import contextlib

        from ally_companion.features.storage import (
            _validate_steam_library_root,
            preview_or_archive_steam_game,
            preview_or_restore_archived_game,
            run_steam_move_with_progress,
        )
        from ally_companion.jobs import JobCancelledError

        # 1. Pre-existing destination game folder + appmanifest must NEVER be deleted when async Steam move is cancelled
        with tempfile.TemporaryDirectory() as tmp_mv:
            mv_root = Path(tmp_mv)
            src_lib = mv_root / "SrcSteam"
            dst_lib = mv_root / "DstSteam"
            src_game = src_lib / "steamapps" / "common" / "CoolGame"
            dst_game = dst_lib / "steamapps" / "common" / "CoolGame"
            src_game.mkdir(parents=True)
            dst_game.mkdir(parents=True)
            (src_game / "game.bin").write_bytes(b"SOURCE_PAYLOAD" * 64)
            preexisting_file = dst_game / "preexisting_user_file.dat"
            preexisting_file.write_bytes(b"DO_NOT_DELETE_PREEXISTING_DATA")
            src_acf = src_lib / "steamapps" / "appmanifest_777777.acf"
            src_acf.write_text(
                '"AppState"\n{\n\t"appid"\t\t"777777"\n\t"name"\t\t"CoolGame"\n'
                '\t"installdir"\t\t"CoolGame"\n\t"SizeOnDisk"\t\t"896"\n}\n',
                encoding="utf-8",
            )
            dst_acf = dst_lib / "steamapps" / "appmanifest_777777.acf"
            dst_acf.write_text('"AppState"\n{\n\t"appid"\t\t"777777"\n\t"name"\t\t"PreexistingCoolGame"\n}\n', encoding="utf-8")
            vdf_file = src_lib / "steamapps" / "libraryfolders.vdf"
            vdf_file.write_text(
                f'"libraryfolders"\n{{\n\t"0"\n\t{{\n\t\t"path"\t\t"{src_lib}"\n'
                '\t\t"apps"\n\t\t{\n\t\t\t"777777"\t\t"896"\n\t\t}\n\t}\n}\n',
                encoding="utf-8",
            )

            class _CancelDuringCopyReporter:
                def __init__(self) -> None:
                    self._cancelled = False

                def is_cancelled(self) -> bool:
                    return self._cancelled

                def update(self, **kwargs: Any) -> None:
                    if kwargs.get("stage") == "copying":
                        self._cancelled = True

            fake_inv = {
                "steam_path": str(src_lib),
                "steam_libraries": [str(src_lib), str(dst_lib)],
                "volumes": [
                    {"letter": "C", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3},
                    {"letter": "D", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3},
                ],
                "games": [
                    {
                        "id": "777777",
                        "name": "CoolGame",
                        "store": "steam",
                        "drive": "C",
                        "library": str(src_lib),
                        "install_dir": str(src_game),
                        "installdir": "CoolGame",
                        "acf_path": str(src_acf),
                        "size_bytes": 896,
                    }
                ],
            }
            tx_mv = _LocalPythonTransport(ps_stdout="explorer")
            rep = _CancelDuringCopyReporter()
            with (
                mock.patch("ally_companion.features.storage.list_installed_games", return_value=fake_inv),
                mock.patch(
                    "ally_companion.features.storage.preview_or_move_steam_game",
                    return_value={
                        "dry_run": True,
                        "game": "CoolGame",
                        "from": str(src_lib),
                        "to": str(dst_lib),
                        "dest_drive": "D",
                        "dest_fs": "NTFS",
                        "size_bytes": 896,
                        "advisories": [],
                    },
                ),
                self.assertRaises(JobCancelledError),
            ):
                run_steam_move_with_progress(tx_mv, appid="777777", dest_drive_letter="D", progress=rep)

            self.assertTrue(dst_game.is_dir())
            self.assertTrue(preexisting_file.is_file())
            self.assertEqual(preexisting_file.read_bytes(), b"DO_NOT_DELETE_PREEXISTING_DATA")
            self.assertTrue(dst_acf.is_file())
            self.assertIn("PreexistingCoolGame", dst_acf.read_text(encoding="utf-8"))

        # 2. Drive-root Steam library ("D:\\") is permitted for move & archive-restore while "C:\\" stays blocked
        self.assertEqual(_validate_steam_library_root("D:\\"), "D:\\")
        with self.assertRaises(SafetyViolationError):
            _validate_steam_library_root("C:\\")

        with tempfile.TemporaryDirectory() as tmp_dr:
            dr_root = Path(tmp_dr)
            c_steam = dr_root / "C_Steam"
            d_root_dir = dr_root / "D_DriveRoot"
            d_archive = dr_root / "D_SteamArchive"
            c_common = c_steam / "steamapps" / "common" / "IndieTitle"
            c_common.mkdir(parents=True)
            d_root_dir.mkdir(parents=True)
            (c_common / "data.pak").write_bytes(b"DRIVE_ROOT_STEAM_TEST" * 16)
            c_acf = c_steam / "steamapps" / "appmanifest_554433.acf"
            c_acf.write_text(
                '"AppState"\n{\n\t"appid"\t\t"554433"\n\t"name"\t\t"IndieTitle"\n'
                '\t"installdir"\t\t"IndieTitle"\n\t"SizeOnDisk"\t\t"336"\n}\n',
                encoding="utf-8",
            )
            c_vdf = c_steam / "steamapps" / "libraryfolders.vdf"
            c_vdf.write_text(
                f'"libraryfolders"\n{{\n\t"0"\n\t{{\n\t\t"path"\t\t"{c_steam}"\n'
                '\t\t"apps"\n\t\t{\n\t\t\t"554433"\t\t"336"\n\t\t}\n\t}\n'
                '\t"1"\n\t{\n\t\t"path"\t\t"D:\\\\"\n\t\t"apps"\n\t\t{\n\t\t}\n\t}\n}\n',
                encoding="utf-8",
            )

            class _DriveRootTranslateTx(_LocalPythonTransport):
                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    if "Win32_ComputerSystem" in script:
                        return CommandResult(0, json.dumps({"model": "RC72LA", "total_ram_gb": 24}), "")
                    return super().run_powershell(script, timeout=timeout)

                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    patched = script.replace(json.dumps("D:\\"), json.dumps(str(d_root_dir)))
                    patched = patched.replace(json.dumps(r"D:\SteamArchive"), json.dumps(str(d_archive)))
                    return super().run_python(patched, timeout=timeout)

            tx_dr = _DriveRootTranslateTx(ps_stdout="explorer")
            dr_inv_c = {
                "steam_path": str(c_steam),
                "steam_libraries": [str(c_steam), "D:\\"],
                "volumes": [
                    {"letter": "C", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3},
                    {"letter": "D", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3},
                ],
                "games": [
                    {
                        "id": "554433",
                        "name": "IndieTitle",
                        "store": "steam",
                        "drive": "C",
                        "library": str(c_steam),
                        "install_dir": str(c_common),
                        "installdir": "IndieTitle",
                        "acf_path": str(c_acf),
                        "size_bytes": 336,
                    }
                ],
            }
            with mock.patch("ally_companion.features.storage.list_installed_games", return_value=dr_inv_c):
                mv_out = preview_or_move_steam_game(tx_dr, appid="554433", dest_drive_letter="D", dry_run=False)
            self.assertTrue(mv_out["ok"])
            self.assertTrue((d_root_dir / "steamapps" / "common" / "IndieTitle" / "data.pak").is_file())

            # Archive from D:\ drive-root library and restore back into D:\ drive-root library
            dr_inv_d = {
                **dr_inv_c,
                "games": [
                    {
                        "id": "554433",
                        "name": "IndieTitle",
                        "store": "steam",
                        "drive": "D",
                        "library": str(d_root_dir),
                        "install_dir": str(d_root_dir / "steamapps" / "common" / "IndieTitle"),
                        "installdir": "IndieTitle",
                        "acf_path": str(d_root_dir / "steamapps" / "appmanifest_554433.acf"),
                        "size_bytes": 336,
                    }
                ],
            }
            with mock.patch("ally_companion.features.storage.list_installed_games", return_value=dr_inv_d):
                arc_out = preview_or_archive_steam_game(tx_dr, appid="554433", archive_drive_letter="D", dry_run=False)
            self.assertTrue(arc_out["ok"])
            self.assertFalse((d_root_dir / "steamapps" / "common" / "IndieTitle").exists())

            dr_inv_arch = {
                **dr_inv_c,
                "games": [
                    {
                        "id": "554433",
                        "name": "IndieTitle",
                        "store": "steam_archived",
                        "drive": "D",
                        "library": str(d_archive),
                        "install_dir": str(d_archive / "steamapps" / "common" / "IndieTitle"),
                        "installdir": "IndieTitle",
                        "acf_path": str(d_archive / "steamapps" / "appmanifest_554433.acf"),
                        "size_bytes": 336,
                    }
                ],
            }
            with mock.patch("ally_companion.features.storage.list_installed_games", return_value=dr_inv_arch):
                rest_dr = preview_or_restore_archived_game(tx_dr, appid="554433", dest_drive_letter="D", dry_run=False)
            self.assertTrue(rest_dr["ok"])
            self.assertTrue((d_root_dir / "steamapps" / "common" / "IndieTitle" / "data.pak").is_file())

        # 3. Read-only (0o444) save overwrite, mid-swap rollback without .ally_rb.<pid>.tmp leaks, and nested ADS rel_path rejection
        with tempfile.TemporaryDirectory() as tmp_sv:
            sv_root = Path(tmp_sv)
            backup_root = sv_root / "AllyCompanion"
            saves_store = backup_root / "Saves"
            live_dir = sv_root / "LiveGameSaves"
            live_dir.mkdir(parents=True)
            slot1 = live_dir / "slot1_readonly.sav"
            slot2 = live_dir / "slot2_second.sav"
            slot1.write_bytes(b"ORIGINAL_READONLY_V1")
            slot2.write_bytes(b"ORIGINAL_SLOT2_V1")
            os.chmod(slot1, 0o444)

            sv_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[],
                backup_root=str(backup_root),
                user_profile=str(sv_root / "User"),
            )
            tx_sv = _LocalPythonTransport(ps_stdout="explorer")
            try:
                # Build a valid NativeFolders snapshot with 2 files
                snap_id = "NativeFolders_20261222_040000"
                snap_dir = saves_store / snap_id
                f0_dir = snap_dir / "0_TestRPG"
                f0_dir.mkdir(parents=True)
                new_b1 = b"RESTORED_OVER_READONLY_V2"
                new_b2 = b"RESTORED_SLOT2_V2"
                (f0_dir / "slot1_readonly.sav").write_bytes(new_b1)
                (f0_dir / "slot2_second.sav").write_bytes(new_b2)
                os.chmod(f0_dir / "slot1_readonly.sav", 0o444)
                manifest = {
                    "snapshot_id": snap_id,
                    "kind": "native_folders",
                    "created_at": "2026-12-22T04:00:00-05:00",
                    "total_files": 2,
                    "total_bytes": len(new_b1) + len(new_b2),
                    "folders": [
                        {
                            "label": "TestRPG",
                            "folder_key": "0_TestRPG",
                            "source_path": str(live_dir),
                            "file_count": 2,
                            "total_bytes": len(new_b1) + len(new_b2),
                            "files": [
                                {
                                    "rel_path": "slot1_readonly.sav",
                                    "bytes": len(new_b1),
                                    "sha256": hashlib.sha256(new_b1).hexdigest(),
                                },
                                {
                                    "rel_path": "slot2_second.sav",
                                    "bytes": len(new_b2),
                                    "sha256": hashlib.sha256(new_b2).hexdigest(),
                                },
                            ],
                        }
                    ],
                }
                (snap_dir / "snapshot_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

                # (a) Tampered ADS rel_path ("Slot1/save.sav:evil") must be rejected
                ads_snap_id = "NativeFolders_20261222_040001_ads"
                ads_dir = saves_store / ads_snap_id
                (ads_dir / "0_TestRPG" / "Slot1").mkdir(parents=True)
                ads_manifest = {
                    **manifest,
                    "snapshot_id": ads_snap_id,
                    "folders": [
                        {
                            **manifest["folders"][0],
                            "files": [
                                {
                                    "rel_path": "Slot1/save.sav:evil",
                                    "bytes": len(new_b1),
                                    "sha256": hashlib.sha256(new_b1).hexdigest(),
                                }
                            ],
                        }
                    ],
                }
                (ads_dir / "snapshot_manifest.json").write_text(json.dumps(ads_manifest, indent=2), encoding="utf-8")
                with (
                    mock.patch("ally_companion.features.saves.discover_environment", return_value=sv_env),
                    self.assertRaisesRegex(SafetyViolationError, "stream character|Unsafe"),
                ):
                    preview_or_restore_save_snapshot(tx_sv, snapshot_id=ads_snap_id, dry_run=True)

                # (b) Mid-swap failure after replacing read-only slot1 must roll back slot1 cleanly and leave zero .ally_rb.*.tmp files
                class _MidSwapFailTx(_LocalPythonTransport):
                    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                        inject = (
                            "import os as _os\n"
                            "_orig_rep = _os.replace\n"
                            "_rep_calls = {'n': 0}\n"
                            "def _fail_second_replace(src, dst):\n"
                            "    if '.ally_restore.' in str(src):\n"
                            "        _rep_calls['n'] += 1\n"
                            "        if _rep_calls['n'] == 2:\n"
                            "            raise OSError('Simulated mid-swap write fault on slot2')\n"
                            "    return _orig_rep(src, dst)\n"
                            "_os.replace = _fail_second_replace\n"
                        )
                        return super().run_python(inject + script, timeout=timeout)

                with (
                    mock.patch("ally_companion.features.saves.discover_environment", return_value=sv_env),
                    self.assertRaisesRegex(SafetyViolationError, "Simulated mid-swap write fault"),
                ):
                    preview_or_restore_save_snapshot(_MidSwapFailTx(ps_stdout="explorer"), snapshot_id=snap_id, dry_run=False)
                self.assertEqual(slot1.read_bytes(), b"ORIGINAL_READONLY_V1")
                self.assertEqual(slot2.read_bytes(), b"ORIGINAL_SLOT2_V1")
                self.assertEqual(list(live_dir.glob("*.tmp")), [])

                # (c) Clean restore succeeds over read-only 0o444 slot1
                with mock.patch("ally_companion.features.saves.discover_environment", return_value=sv_env):
                    ok_rest = preview_or_restore_save_snapshot(tx_sv, snapshot_id=snap_id, dry_run=False)
                self.assertTrue(ok_rest["ok"])
                self.assertEqual(slot1.read_bytes(), new_b1)
                self.assertEqual(slot2.read_bytes(), new_b2)
                self.assertEqual(list(live_dir.glob("*.tmp")), [])
            finally:
                for p in sv_root.rglob("*"):
                    if p.is_file() and not p.is_symlink():
                        with contextlib.suppress(OSError):
                            os.chmod(p, 0o644)

    def test_round5_sync_steam_move_cleans_readonly_dest_acf_on_vdf_rollback(self) -> None:
        import contextlib

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_lib = root / "C_Steam"
            dest_lib = root / "D_Steam"
            (src_lib / "steamapps" / "common" / "Portal 2").mkdir(parents=True)
            (dest_lib / "steamapps" / "common").mkdir(parents=True)

            game_bin = src_lib / "steamapps" / "common" / "Portal 2" / "portal2.exe"
            game_bin.write_bytes(b"P2" * 2048)

            src_acf = src_lib / "steamapps" / "appmanifest_620.acf"
            src_acf.write_text(
                '"AppState"\n{\n\t"appid"\t\t"620"\n\t"name"\t\t"Portal 2"\n\t"installdir"\t\t"Portal 2"\n\t"SizeOnDisk"\t\t"4096"\n\t"StateFlags"\t\t"4"\n}\n',
                encoding="utf-8",
            )
            os.chmod(src_acf, 0o444)

            vdf_file = src_lib / "steamapps" / "libraryfolders.vdf"
            vdf_file.write_text(
                f'"libraryfolders"\n{{\n\t"0"\n\t{{\n\t\t"path"\t\t"{src_lib}"\n\t\t"apps"\n\t\t{{\n\t\t\t"620"\t\t"4096"\n\t\t}}\n\t}}\n}}\n',
                encoding="utf-8",
            )
            os.chmod(vdf_file, 0o444)

            fake_inv = {
                "steam_running": False,
                "steam_path": str(src_lib),
                "steam_libraries": [str(src_lib), str(dest_lib)],
                "volumes": [
                    {"letter": "C", "root": str(src_lib), "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 512 * 1024**3},
                    {"letter": "D", "root": str(dest_lib), "fs": "NTFS", "free_bytes": 120 * 1024**3, "total_bytes": 256 * 1024**3},
                ],
                "games": [
                    {
                        "store": "steam",
                        "id": "620",
                        "name": "Portal 2",
                        "drive": "C",
                        "library": str(src_lib),
                        "installdir": "Portal 2",
                        "install_dir": str(src_lib / "steamapps" / "common" / "Portal 2"),
                        "acf_path": str(src_acf),
                        "size_bytes": 4096,
                    }
                ],
            }

            class _FailVdfWriteTx(_LocalPythonTransport):
                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    patched = script.replace(
                        json.dumps(r"D:\SteamLibrary"),
                        json.dumps(str(dest_lib)),
                    )
                    if "def _cleanup_dest(" in patched:
                        inject = (
                            "import os as _os\n"
                            "_orig_replace = _os.replace\n"
                            "def _fail_vdf_replace(s, d):\n"
                            "    if str(d).endswith('libraryfolders.vdf'):\n"
                            f"        assert _os.path.isfile({json.dumps(str(dest_lib / 'steamapps' / 'appmanifest_620.acf'))}), 'dest_acf was not written to dest_lib prior to VDF failure'\n"
                            "        raise PermissionError('Simulated VDF commit failure')\n"
                            "    return _orig_replace(s, d)\n"
                            "_os.replace = _fail_vdf_replace\n"
                        )
                        return super().run_python(inject + patched, timeout=timeout)
                    return super().run_python(patched, timeout=timeout)

            try:
                with (
                    mock.patch("ally_companion.features.storage.list_installed_games", return_value=fake_inv),
                    self.assertRaisesRegex(SafetyViolationError, "Steam's list of game folders could not be updated"),
                ):
                    preview_or_move_steam_game(
                        _FailVdfWriteTx(ps_stdout='{"Manufacturer":"ASUSTeK","Model":"RC72LA"}'),
                        appid="620",
                        dest_drive_letter="D",
                        dry_run=False,
                    )
                self.assertFalse((dest_lib / "steamapps" / "appmanifest_620.acf").exists())
                self.assertFalse((dest_lib / "steamapps" / "common" / "Portal 2").exists())
                self.assertTrue(src_acf.is_file())
                self.assertTrue(game_bin.is_file())
            finally:
                for p in root.rglob("*"):
                    if p.is_file() and not p.is_symlink():
                        with contextlib.suppress(OSError):
                            os.chmod(p, 0o644)


if __name__ == "__main__":
    unittest.main()
