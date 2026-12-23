import contextlib
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ally_companion.features.mods.archive import (
    inspect_zip_archive,
    parse_fomod_xml,
    safe_extract_zip,
)
from ally_companion.features.mods.engines import (
    get_backup_root_label,
    install_mod_archive,
    remove_or_toggle_mod,
)
from ally_companion.features.saves import run_save_backup
from ally_companion.features.storage import preview_or_move_steam_game
from ally_companion.safety import (
    SafetyViolationError,
    assert_safe_archive_member,
    assert_safe_drive_letter,
    assert_safe_steam_appid,
    assert_safe_windows_target,
    is_protected_windows_path,
    record_rollback_manifest,
    sanitize_ssh_field,
    validate_single_folder_name,
    validate_storage_move,
    verify_directory_parity,
)
from ally_companion.transport.base import CommandResult
from ally_companion.transport.ssh import SshTransport


class TestSafetyGuardrails(unittest.TestCase):
    def test_protected_windows_paths_blocked(self) -> None:
        for bad in (
            r"C:\Windows\System32\drivers",
            r"C:\ProgramData\ssh\sshd_config",
            r"C:\Users\Player\AppData\Local\ASUS\Armoury",
            r"C:\EFI\Microsoft",
            r"D:",
        ):
            self.assertTrue(is_protected_windows_path(bad), bad)
            with self.assertRaises(SafetyViolationError):
                assert_safe_windows_target(bad)

    def test_traversal_and_allowed_roots_enforced(self) -> None:
        with self.assertRaises(SafetyViolationError):
            assert_safe_windows_target(r"D:\SteamLibrary\..\Windows")
        with self.assertRaises(SafetyViolationError):
            assert_safe_windows_target(r"E:\OtherFolder\Game", allowed_roots=[r"D:\SteamLibrary"])
        ok = assert_safe_windows_target(r"D:\SteamLibrary\steamapps\common\Game", allowed_roots=[r"D:\SteamLibrary"])
        self.assertIn("SteamLibrary", ok)

    def test_storage_move_blocks_xbox_on_exfat_and_running_steam(self) -> None:
        with self.assertRaises(SafetyViolationError):
            validate_storage_move(
                store_type="xbox",
                dest_fs="exFAT",
                running_processes=[],
                transfer_bytes=1024,
                dest_free_bytes=50 * 1024**3,
            )
        with self.assertRaises(SafetyViolationError):
            validate_storage_move(
                store_type="steam",
                dest_fs="exFAT",
                running_processes=["steam.exe"],
                transfer_bytes=1024,
                dest_free_bytes=50 * 1024**3,
            )
        with self.assertRaises(SafetyViolationError):
            validate_storage_move(
                store_type="steam",
                dest_fs="NTFS",
                running_processes=[],
                transfer_bytes=10 * 1024**3,
                dest_free_bytes=11 * 1024**3,  # misses 2 GiB safety buffer
            )
        res = validate_storage_move(
            store_type="steam",
            dest_fs="exFAT",
            running_processes=[],
            transfer_bytes=2 * 1024**3,
            dest_free_bytes=20 * 1024**3,
            hardware_model="RC71L",
        )
        self.assertTrue(res["allowed"])
        self.assertTrue(any("RC71L" in msg for msg in res["advisories"]))

    def test_directory_parity_and_rollback_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src_game"
            dst = root / "dst_game"
            src.mkdir()
            dst.mkdir()
            (src / "a.bin").write_bytes(b"hello")
            (dst / "a.bin").write_bytes(b"hello")
            report = verify_directory_parity(src, dst)
            self.assertTrue(report.matched)
            self.assertEqual(report.dest_files, 1)

            (dst / "a.bin").write_bytes(b"oops")
            with self.assertRaises(SafetyViolationError):
                verify_directory_parity(src, dst)

            manifest_path = record_rollback_manifest(root / "backups", "mod_overwrite_demo", str(dst), [src / "a.bin"])
            self.assertTrue(manifest_path.is_file())
            self.assertIn("a.bin", manifest_path.read_text(encoding="utf-8"))

    def test_archive_zip_slip_and_fomod(self) -> None:
        for bad in ("../evil.dll", "/abs/path.txt", "C:drive.txt", "sub/../../escape.exe"):
            with self.assertRaises(SafetyViolationError):
                assert_safe_archive_member(bad)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_zip = root / "bad.zip"
            with zipfile.ZipFile(bad_zip, "w") as zf:
                zf.writestr("../../outside.txt", "bad")
            with self.assertRaises(SafetyViolationError):
                inspect_zip_archive(bad_zip)

            good_zip = root / "good.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("MyMod/manifest.json", '{"Name":"MyMod"}')
                zf.writestr(
                    "fomod/ModuleConfig.xml",
                    '<config><moduleName>Demo Mod</moduleName><installSteps><installStep name="Step 1">'
                    '<optionalFileGroups><group name="Preset" type="SelectExactlyOne"><plugins>'
                    '<plugin name="Standard"><description>Recommended</description></plugin>'
                    "</plugins></group></optionalFileGroups></installStep></installSteps></config>",
                )
            extracted = safe_extract_zip(good_zip, root / "out")
            self.assertEqual(len(extracted), 2)
            parsed = parse_fomod_xml((root / "out" / "fomod" / "ModuleConfig.xml").read_text(encoding="utf-8"))
            self.assertEqual(parsed["module_name"], "Demo Mod")
            self.assertEqual(parsed["steps"][0]["groups"][0]["plugins"][0]["name"], "Standard")

    def test_hardened_path_ssh_mod_and_zip_bomb_guards(self) -> None:
        # Protected UNC, Users root, and ASUS vendor paths
        for bad in (
            r"\\fileserver\share\Mods",
            r"C:\Users",
            r"C:\Program Files\ASUS\Armoury",
            r"C:\Program Files\WindowsApps\App",
        ):
            self.assertTrue(is_protected_windows_path(bad), bad)
            with self.assertRaises(SafetyViolationError):
                assert_safe_windows_target(bad)

        # Single folder validation blocks traversal, empty, and Windows reserved names
        for bad_name in ("", ".", "..", "a/b", r"a\b", "CON", "NUL.txt", "mod.", "foo:bar"):
            with self.assertRaises(SafetyViolationError):
                validate_single_folder_name(bad_name)
        self.assertEqual(validate_single_folder_name("MyCoolMod"), "MyCoolMod")

        # Drive letter & Steam AppID validation
        self.assertEqual(assert_safe_drive_letter("d:\\"), "D")
        with self.assertRaises(SafetyViolationError):
            assert_safe_drive_letter("..\\C")
        self.assertEqual(assert_safe_steam_appid("413150"), "413150")
        with self.assertRaises(SafetyViolationError):
            assert_safe_steam_appid("413150; rm -rf")

        # SSH option/command injection rejection
        for bad_ssh in ("-oProxyCommand=calc.exe", "ally;whoami", "host name", "user`id`"):
            with self.assertRaises(SafetyViolationError):
                sanitize_ssh_field(bad_ssh, "host", allow_empty=False)
        with self.assertRaises(SafetyViolationError):
            SshTransport(host="-oProxyCommand=calc")._base_cmd()
        with self.assertRaises(SafetyViolationError):
            SshTransport(host="192.168.1.50", port=70000)._base_cmd()

        # remove_or_toggle_mod refuses empty / '.' / '..' so Mods root cannot be deleted
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mods_dir = root / "Mods"
            mods_dir.mkdir()
            (mods_dir / "KeepMe").mkdir()
            (mods_dir / "KeepMe" / "file.txt").write_text("ok", encoding="utf-8")
            for bad_mod in ("", ".", "..", "../Mods", "CON"):
                with self.assertRaises(SafetyViolationError):
                    remove_or_toggle_mod(
                        target_mod_dir=mods_dir,
                        mod_name=bad_mod,
                        action="remove",
                        backup_root=root / "backups",
                    )
            self.assertTrue((mods_dir / "KeepMe" / "file.txt").is_file())

            # Zip extraction enforces byte cap on actual stream even with small max_bytes
            big_zip = root / "big.zip"
            with zipfile.ZipFile(big_zip, "w") as zf:
                zf.writestr("Mod/data.bin", b"A" * 2048)
            with self.assertRaises(SafetyViolationError):
                safe_extract_zip(big_zip, root / "extract_cap", max_bytes=1024)

            # Reserved filename inside archive is blocked
            res_zip = root / "reserved.zip"
            with zipfile.ZipFile(res_zip, "w") as zf:
                zf.writestr("Mod/CON.txt", b"x")
            with self.assertRaises(SafetyViolationError):
                inspect_zip_archive(res_zip)

            # Reserved archive stem cannot target Windows device name on install
            con_zip = root / "CON.zip"
            with zipfile.ZipFile(con_zip, "w") as zf:
                zf.writestr("ok.txt", b"x")
            with self.assertRaises(SafetyViolationError):
                install_mod_archive(
                    con_zip,
                    game_name="Stardew Valley",
                    target_mod_dir=mods_dir,
                    backup_root=root / "backups",
                    dry_run=False,
                )

    def test_storage_move_rejects_invalid_drive_and_missing_game(self) -> None:
        class _EmptyTransport:
            def probe(self) -> dict:
                return {"ok": True}

            def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                return CommandResult(0, "", "")

            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                return CommandResult(0, "[]", "")

        with self.assertRaises(SafetyViolationError):
            preview_or_move_steam_game(_EmptyTransport(), appid="413150", dest_drive_letter="..\\bad", dry_run=True)

    def test_ssh_user_spaces_key_env_expansion_and_empty_backup_guard(self) -> None:
        # Windows account names with spaces and quoted hosts/keys work safely
        self.assertEqual(
            sanitize_ssh_field("First Last", "Handheld username", allow_empty=True, allow_spaces=True),
            "First Last",
        )
        self.assertEqual(
            sanitize_ssh_field('"192.168.1.45"', "Handheld host", allow_empty=False),
            "192.168.1.45",
        )
        prev = os.environ.get("TEST_ALLY_USERPROFILE")
        os.environ["TEST_ALLY_USERPROFILE"] = "/tmp/First Last"
        try:
            cmd = SshTransport(
                host="192.168.1.45",
                ssh_user="First Last",
                ssh_key='"$TEST_ALLY_USERPROFILE/.ssh/id_ed25519_ally_companion"',
            )._base_cmd()
            self.assertIn(str(Path("/tmp/First Last/.ssh/id_ed25519_ally_companion")), cmd)
            idx = cmd.index("-l")
            self.assertEqual(cmd[idx + 1], "First Last")
            self.assertEqual(cmd[-1], "192.168.1.45")
        finally:
            if prev is None:
                os.environ.pop("TEST_ALLY_USERPROFILE", None)
            else:
                os.environ["TEST_ALLY_USERPROFILE"] = prev

        class _NoBackupTransport:
            def probe(self) -> dict:
                return {"ok": False}

            def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                return CommandResult(1, "", "unreachable")

            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                return CommandResult(1, "", "unreachable")

        save_out = run_save_backup(_NoBackupTransport(), dry_run=False)
        self.assertFalse(save_out["ok"])
        self.assertEqual(save_out["backup_dir"], "")
        self.assertEqual(get_backup_root_label(_NoBackupTransport()), "")

    def test_xbox_game_blocked_even_on_ntfs_and_vdf_move_simulation(self) -> None:
        import json as _json

        class _FakeXboxAndSteamTransport:
            def __init__(self, inv_payload: dict) -> None:
                self.inv_payload = inv_payload

            def probe(self) -> dict:
                return {"ok": True}

            def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                if "Get-Process" in script:
                    return CommandResult(0, "explorer,svchost", "")
                return CommandResult(0, _json.dumps({"model": "RC72LA", "total_ram_gb": 24, "os_caption": "Windows 11"}), "")

            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                if "steam_libs =" in script:
                    return CommandResult(
                        0,
                        _json.dumps([
                            {
                                "store": "xbox",
                                "id": "HaloInfinite",
                                "name": "Halo Infinite",
                                "drive": "C",
                                "library": r"C:\XboxGames",
                                "install_dir": r"C:\XboxGames\Halo Infinite",
                                "size_bytes": 1000,
                            }
                        ]),
                        "",
                    )
                return CommandResult(0, _json.dumps(self.inv_payload), "")

        fake_inv = {
            "username": "Player",
            "user_profile": r"C:\Users\Player",
            "steam_path": r"C:\Program Files (x86)\Steam",
            "steam_libraries": [r"C:\Program Files (x86)\Steam"],
            "xbox_roots": [r"C:\XboxGames"],
            "emulation_roots": [],
            "volumes": [
                {"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 100 * 1024**3, "total_bytes": 500 * 1024**3},
                {"letter": "E", "root": "E:\\", "fs": "NTFS", "free_bytes": 100 * 1024**3, "total_bytes": 500 * 1024**3},
            ],
        }
        with self.assertRaisesRegex(SafetyViolationError, "Only Steam games"):
            preview_or_move_steam_game(
                _FakeXboxAndSteamTransport(fake_inv),
                appid="HaloInfinite",
                dest_drive_letter="E",
                dry_run=False,
            )

        # Simulate storage.py embedded VDF parser & dump on libraryfolders.vdf with comments and empty values
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_lib = root / "Steam"
            dst_lib = root / "SD" / "SteamLibrary"
            src_sa = src_lib / "steamapps"
            src_game = src_sa / "common" / "TestGame"
            src_game.mkdir(parents=True)
            ro_file = src_game / "data.pak"
            ro_file.write_bytes(b"gamebytes123")
            ro_file.chmod(0o444)
            src_acf = src_sa / "appmanifest_413150.acf"
            src_acf.write_text('"AppState"\n{\n\t"appid"\t\t"413150"\n\t"name"\t\t"TestGame"\n\t"installdir"\t\t"TestGame"\n\t"SizeOnDisk"\t\t"12"\n}\n', encoding="utf-8")
            vdf_file = src_sa / "libraryfolders.vdf"
            vdf_file.write_text(
                '// Steam library config\n"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"'
                + str(src_lib).replace("\\", "\\\\")
                + '"\n\t\t"label"\t\t""\n\t\t"apps"\n\t\t{\n\t\t\t"413150"\t\t"12"\n\t\t}\n\t}\n}\n',
                encoding="utf-8",
            )

            import ally_companion.features.storage as storage_mod
            script = storage_mod._build_cold_archive_transfer_script(
                src_dir=str(src_game),
                acf_path=str(src_acf),
                src_lib=str(src_lib),
                dest_lib=str(dst_lib),
                appid="413150",
                vdf_path=str(vdf_file),
                mode="move",
            )
            ns: dict[str, object] = {}
            exec(script, ns)  # noqa: S102
            self.assertFalse(src_game.exists())
            self.assertTrue((dst_lib / "steamapps" / "common" / "TestGame" / "data.pak").is_file())
            self.assertTrue((dst_lib / "steamapps" / "appmanifest_413150.acf").is_file())
            self.assertTrue((src_sa / "libraryfolders.vdf.ally_companion.bak").is_file())
            vdf_after = vdf_file.read_text(encoding="utf-8")
            self.assertIn(str(dst_lib).replace("\\", "\\\\"), vdf_after)
            self.assertIn('"413150"', vdf_after)


    def test_drive_relative_backslash_rooted_unc_and_config_path_guards(self) -> None:
        from ally_companion.config import CompanionConfig
        from ally_companion.features.mods.engines import list_installed_mods
        from ally_companion.transport.base import validate_upload_destination

        for bad_path in (
            r"C:Windows\System32",
            r"c:programdata\ssh",
            r"D:Games\Stardew",
            r"\Windows\System32",
            r"\Games\Indie",
            "/",
            "\\",
            r"relative\path",
            "relative/path",
            r"\\192.0.2.99\share\Game",
            "//192.0.2.99/share/Game",
        ):
            self.assertTrue(is_protected_windows_path(bad_path), bad_path)
            with self.assertRaises(SafetyViolationError, msg=bad_path):
                assert_safe_windows_target(bad_path)
            with self.assertRaises(SafetyViolationError, msg=bad_path):
                validate_upload_destination(bad_path)
            with self.assertRaises(SafetyViolationError, msg=bad_path):
                CompanionConfig().add_custom_mod_target("BadTarget", bad_path)
            with self.assertRaises(SafetyViolationError, msg=bad_path):
                CompanionConfig().upsert_device(
                    device_id="d1",
                    name="Test",
                    host="192.168.1.50",
                    data_root=bad_path,
                )

        class _NoOpTransport:
            def probe(self) -> dict:
                return {"ok": True}

            def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                return CommandResult(0, "", "")

            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                raise AssertionError("run_python must not execute on unvalidated install_dir")

        for bad_install_dir in (
            r"C:\Windows\System32",
            r"C:Windows\System32",
            r"\Windows\System32",
            r"\\192.0.2.99\share\Game",
            "//192.0.2.99/share/Game",
        ):
            with self.assertRaises(SafetyViolationError, msg=bad_install_dir):
                list_installed_mods(_NoOpTransport(), bad_install_dir)

    def test_readonly_appmanifest_acf_move_and_cold_archive_succeed_cleanly(self) -> None:

        import ally_companion.features.storage as storage_mod

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src_lib = root / "SteamC"
            dst_lib = root / "SteamD"
            arch_lib = root / "SteamArchiveD"
            src_sa = src_lib / "steamapps"
            src_game = src_sa / "common" / "ReadOnlyAcfGame"
            src_game.mkdir(parents=True)
            (src_game / "game.bin").write_bytes(b"PAYLOAD_RO_ACF")

            src_acf = src_sa / "appmanifest_555111.acf"
            acf_text = (
                '"AppState"\n{\n\t"appid"\t\t"555111"\n\t"name"\t\t"ReadOnlyAcfGame"\n'
                '\t"installdir"\t\t"ReadOnlyAcfGame"\n\t"SizeOnDisk"\t\t"14"\n}\n'
            )
            src_acf.write_text(acf_text, encoding="utf-8")
            os.chmod(src_acf, 0o444)

            vdf_file = src_sa / "libraryfolders.vdf"
            vdf_file.write_text(
                '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"'
                + str(src_lib).replace("\\", "\\\\")
                + '"\n\t\t"label"\t\t""\n\t\t"apps"\n\t\t{\n\t\t\t"555111"\t\t"14"\n\t\t}\n\t}\n}\n',
                encoding="utf-8",
            )

            try:
                # 1. Execute py_move against 0o444 appmanifest_555111.acf
                move_script = storage_mod._build_cold_archive_transfer_script(
                    src_dir=str(src_game),
                    acf_path=str(src_acf),
                    src_lib=str(src_lib),
                    dest_lib=str(dst_lib),
                    appid="555111",
                    vdf_path=str(vdf_file),
                    mode="move",
                )
                exec(move_script, {})  # noqa: S102
                self.assertFalse(src_game.exists())
                self.assertFalse(src_acf.exists())
                moved_acf = dst_lib / "steamapps" / "appmanifest_555111.acf"
                self.assertTrue(moved_acf.is_file())

                # 2. Mark moved .acf 0o444 again and execute cold-archive transfer script
                os.chmod(moved_acf, 0o444)
                arch_script = storage_mod._build_cold_archive_transfer_script(
                    src_dir=str(dst_lib / "steamapps" / "common" / "ReadOnlyAcfGame"),
                    acf_path=str(moved_acf),
                    src_lib=str(dst_lib),
                    dest_lib=str(arch_lib),
                    appid="555111",
                    vdf_path=str(vdf_file),
                    mode="archive",
                )
                exec(arch_script, {})  # noqa: S102
                self.assertFalse(moved_acf.exists())
                self.assertTrue((arch_lib / "steamapps" / "appmanifest_555111.acf").is_file())
            finally:
                for p in root.rglob("appmanifest_*.acf"):
                    with contextlib.suppress(OSError):
                        os.chmod(p, 0o644)

    def test_driveless_forward_slash_win32_trailing_dot_space_and_rollback_disambiguation(self) -> None:
        import inspect

        import ally_companion.features.saves as saves_mod
        from ally_companion.transport.base import validate_upload_destination

        # Extract saves.py embedded _assert_safe_dest helper so all 4 layers are verified identically
        saves_src = inspect.getsource(saves_mod.preview_or_restore_save_snapshot)
        assert_block = saves_src.split("blocked_win_prefixes = (", 1)[1].split("def _assert_no_reparse_or_escape", 1)[0]
        saves_ns: dict[str, object] = {}
        exec(  # noqa: S102
            "import os, posixpath, re\nblocked_win_prefixes = (" + assert_block,
            saves_ns,
        )
        saves_assert_safe_dest = saves_ns["_assert_safe_dest"]
        assert callable(saves_assert_safe_dest)

        adversarial_paths = (
            "/ProgramData/ssh/administrators_authorized_keys",
            "/ProgramData/ssh/sshd_config",
            "/Program Files/ASUS/ArmouryCrate.exe",
            "/Program Files/WindowsApps/Package/app.exe",
            "/Program Files (x86)/ASUS/Service.exe",
            "/EFI/Microsoft/Boot/BCD",
            "/Recovery/WindowsRE/winre.wim",
            "/System Volume Information/WPSettings.dat",
            "/$RECYCLE.BIN/S-1-5-21/item",
            "/Users",
            r"C:\Windows.\System32\cmd.exe",
            r"C:\ProgramData.\ssh\administrators_authorized_keys",
            r"C:\ProgramData \ssh\sshd_config",
            r"C:\PROGRA~1\ASUS\ArmouryCrate.exe",
            r"C:\WINDOW~1\System32\drivers\etc\hosts",
        )
        for bad_p in adversarial_paths:
            self.assertTrue(is_protected_windows_path(bad_p), f"Expected protected: {bad_p}")
            with self.assertRaises(SafetyViolationError, msg=bad_p):
                assert_safe_windows_target(bad_p)
            with self.assertRaises(SafetyViolationError, msg=bad_p):
                validate_upload_destination(bad_p)
            with self.assertRaises(ValueError, msg=bad_p):
                saves_assert_safe_dest(bad_p)

        # Same-second record_rollback_manifest calls for the same action must disambiguate directory names
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            f_a = root / "first.bin"
            f_b = root / "second.bin"
            f_a.write_bytes(b"PAYLOAD_ONE")
            f_b.write_bytes(b"PAYLOAD_TWO")
            bkp_root = root / "RollbackStore"

            m1 = record_rollback_manifest(bkp_root, "mod_overwrite_SameSec", str(root), [f_a])
            m2 = record_rollback_manifest(bkp_root, "mod_overwrite_SameSec", str(root), [f_b])
            self.assertNotEqual(m1.parent, m2.parent)
            self.assertTrue(m1.is_file())
            self.assertTrue(m2.is_file())
            self.assertIn("first.bin", m1.read_text(encoding="utf-8"))
            self.assertNotIn("second.bin", m1.read_text(encoding="utf-8"))
            self.assertIn("second.bin", m2.read_text(encoding="utf-8"))

    def test_round4_leading_slash_helpers_ntfs_ads_control_chars_and_spaced_reserved_stems(self) -> None:
        import inspect
        from unittest import mock

        import ally_companion.features.emudeck as emudeck_mod
        import ally_companion.features.saves as saves_mod
        import ally_companion.features.sd_formatter as sdf_mod
        import ally_companion.features.storage as storage_mod
        import ally_companion.sync as sync_mod
        from ally_companion.discovery.paths import choose_backup_root
        from ally_companion.safety import (
            _validate_manifest_destination_path,
            validate_single_folder_name,
        )

        # 1. Leading-slash helpers must block traversal, protected roots, and os.name == 'nt' drive-less '/' paths
        bad_posix_paths = (
            "/tmp/a/../../Windows/System32",
            "/",
            "/ProgramData/ssh",
            "/Windows/System32",
            "/Program Files/ASUS/Armoury Crate SE",
            "/Users",
        )
        for bp in bad_posix_paths:
            for helper_fn in (
                saves_mod._saves_backup_dir,
                emudeck_mod._saves_backup_dir,
                sync_mod._validate_remote_dir_override,
                sdf_mod._validate_path_allow_posix,
                storage_mod._validate_target_path_allow_posix,
            ):
                with self.assertRaises(SafetyViolationError, msg=f"{helper_fn.__name__} allowed {bp}"):
                    helper_fn(bp)

            chosen = choose_backup_root(
                [{"letter": "D", "free_bytes": 100 * 1024**3, "total_bytes": 256 * 1024**3, "drive_type": 2}],
                user_profile=r"C:\Users\Player",
                preferred_data_root=bp,
            )
            self.assertEqual(chosen, r"D:\AllyCompanion", f"choose_backup_root accepted unsafe {bp}")

        # Under os.name == 'nt', even '/tmp/sandbox_test' must be rejected as a drive-less '/' path
        with mock.patch("ally_companion.safety.os.name", "nt"):
            for helper_fn in (
                saves_mod._saves_backup_dir,
                emudeck_mod._saves_backup_dir,
                sync_mod._validate_remote_dir_override,
                sdf_mod._validate_path_allow_posix,
                storage_mod._validate_target_path_allow_posix,
            ):
                with self.assertRaises(SafetyViolationError):
                    helper_fn("/tmp/sandbox_test")
            self.assertEqual(
                choose_backup_root(
                    [{"letter": "D", "free_bytes": 100 * 1024**3, "total_bytes": 256 * 1024**3, "drive_type": 2}],
                    user_profile=r"C:\Users\Player",
                    preferred_data_root="/tmp/sandbox_test",
                ),
                r"D:\AllyCompanion",
            )

        # 2. NTFS Alternate Data Streams (':'), control chars (<32), and spaced reserved stems ('CON .txt')
        ads_paths = (
            r"C:\Windows::$INDEX_ALLOCATION",
            r"C:\ProgramData::$INDEX_ALLOCATION",
            r"C:\Users::$INDEX_ALLOCATION",
            r"D:\Games\save.sav:evil",
            r"D:\Games\CON .txt",
            "D:\\Games\\bad\nline.sav",
        )
        for ap in ads_paths:
            self.assertTrue(is_protected_windows_path(ap), f"Expected protected/unsafe: {ap}")
            with self.assertRaises(SafetyViolationError, msg=ap):
                assert_safe_windows_target(ap)
            with self.assertRaises(SafetyViolationError, msg=ap):
                _validate_manifest_destination_path(ap)

        for bad_folder in ("bad\nname.zip", "bad\rname.zip", "bad\tname.zip", "CON .txt", "NUL .sav", "file.sav:ads"):
            with self.assertRaises(SafetyViolationError, msg=bad_folder):
                validate_single_folder_name(bad_folder)

        # Embedded saves.py _assert_safe_dest and _assert_safe_rel checks
        saves_src = inspect.getsource(saves_mod.preview_or_restore_save_snapshot)
        rel_block = saves_src.split("blocked_win_prefixes = (", 1)[1].split("def _sha256_stream", 1)[0]
        ns: dict[str, object] = {"_safe_islink": lambda _p: False}
        exec("import os, posixpath, re\nblocked_win_prefixes = (" + rel_block, ns)  # noqa: S102
        s_dest = ns["_assert_safe_dest"]
        s_rel = ns["_assert_safe_rel"]
        assert callable(s_dest) and callable(s_rel)
        for ap in ads_paths:
            with self.assertRaises(ValueError, msg=ap):
                s_dest(ap)
        for bad_rel in ("Slot1/save.sav:evil", "Slot1/CON .txt", "Slot1/bad\nname.sav", "Slot1/trailing "):
            with self.assertRaises(ValueError, msg=bad_rel):
                s_rel(bad_rel)

    def test_round5_provisioning_override_guards_and_non_initial_drive_colons(self) -> None:
        import inspect
        from unittest import mock

        from ally_companion import provisioning as prov_mod
        from ally_companion.features import saves as saves_mod
        from ally_companion.safety import _validate_manifest_destination_path

        blocked_overrides = (
            "/",
            "/Users",
            "/ProgramData/ssh",
            "/ProgramData/ssh/AllyCompanion",
            "/Windows/System32",
            "/Program Files/ASUS/Armoury Crate SE",
            r"/tmp/a\..\..\Windows",
            "/tmp/app:ads",
        )
        for bad_ov in blocked_overrides:
            with self.assertRaises(SafetyViolationError, msg=f"provisioning allowed {bad_ov!r}"):
                prov_mod._validate_override_path_allow_posix(bad_ov)

        self.assertEqual(prov_mod._validate_override_path_allow_posix(""), "")

        with (
            mock.patch("ally_companion.safety.os.name", "nt"),
            self.assertRaises(SafetyViolationError),
        ):
            prov_mod._validate_override_path_allow_posix("/tmp/sandbox_app")

        # Non-initial '[A-Za-z]:' colon segments and POSIX '/c:/...' paths must be rejected
        non_initial_colon_paths = (
            r"D:\Games\x:\sub",
            r"C:\Users\Player\d:\Saves",
            "/c:/Windows/System32",
            "/tmp/x:/sub",
        )
        saves_src = inspect.getsource(saves_mod.preview_or_restore_save_snapshot)
        rel_block = saves_src.split("blocked_win_prefixes = (", 1)[1].split("def _sha256_stream", 1)[0]
        ns: dict[str, object] = {"_safe_islink": lambda _p: False}
        exec("import os, posixpath, re\nblocked_win_prefixes = (" + rel_block, ns)  # noqa: S102
        s_dest = ns["_assert_safe_dest"]
        assert callable(s_dest)

        for cp in non_initial_colon_paths:
            self.assertTrue(is_protected_windows_path(cp), f"Expected unsafe colon path: {cp}")
            with self.assertRaises(SafetyViolationError, msg=cp):
                assert_safe_windows_target(cp)
            with self.assertRaises(SafetyViolationError, msg=cp):
                _validate_manifest_destination_path(cp)
            with self.assertRaises(ValueError, msg=cp):
                s_dest(cp)

    def test_restore_rollback_manifest_handles_245_char_leaf_filename_and_mid_batch_rollback(self) -> None:
        from unittest import mock

        from ally_companion.safety import restore_rollback_manifest

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live_dir = root / "Mods" / "LongAssets"
            live_dir.mkdir(parents=True)

            long_leaf = "mod_asset_" + ("a" * 227) + ".archive"
            self.assertEqual(len(long_leaf), 245)
            second_leaf = "companion_cfg.json"

            f_long = live_dir / long_leaf
            f_second = live_dir / second_leaf
            f_long.write_bytes(b"ORIGINAL_245_CHAR_ARCHIVE_PAYLOAD")
            f_second.write_bytes(b'{"v": 1}')

            manifest = record_rollback_manifest(
                root / "ModBackups",
                "mod_overwrite_long_leaf",
                str(live_dir),
                [f_long, f_second],
            )

            f_long.write_bytes(b"MODIFIED_LIVE_BYTES")
            f_second.write_bytes(b'{"v": 2}')

            # Mid-batch os.replace failure on second file rolls back the 245-char first file cleanly via .ally_rb temp sibling
            real_replace = os.replace
            replace_calls = [0]

            def _fail_second_swap(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
                if ".ally_restore." in str(src):
                    replace_calls[0] += 1
                    if replace_calls[0] == 2:
                        raise OSError("Simulated lock failure on second swap")
                real_replace(src, dst)

            with (
                mock.patch("ally_companion.safety.os.replace", side_effect=_fail_second_swap),
                self.assertRaises(OSError),
            ):
                restore_rollback_manifest(manifest)

            self.assertEqual(f_long.read_bytes(), b"MODIFIED_LIVE_BYTES")
            self.assertEqual(f_second.read_bytes(), b'{"v": 2}')

            # Full restore succeeds cleanly with zero leftover .tmp siblings
            res = restore_rollback_manifest(manifest)
            self.assertTrue(res["ok"])
            self.assertEqual(res["restored_count"], 2)
            self.assertEqual(f_long.read_bytes(), b"ORIGINAL_245_CHAR_ARCHIVE_PAYLOAD")
            self.assertEqual(f_second.read_bytes(), b'{"v": 1}')
            leftover_tmps = [p.name for p in live_dir.iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftover_tmps, [])

    def test_over_260_char_rel_paths_in_transfers_and_save_restore_with_win_lp_realpath(self) -> None:
        import json
        import shutil
        import subprocess
        from unittest import mock

        from ally_companion.discovery.paths import DiscoveredEnvironment
        from ally_companion.features import saves, transfers
        from ally_companion.safety import sha256_file

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup_root = root / "BackupVault"
            user_prof = root / "UserProf"
            save_game_dir = user_prof / "AppData" / "Roaming" / "StardewValley" / "Saves"
            backup_root.mkdir(parents=True)
            save_game_dir.mkdir(parents=True)

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(root / "Steam"),
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[
                    {
                        "letter": "D",
                        "root": str(root),
                        "fs": "NTFS",
                        "free_bytes": 50 * 1024**3,
                        "total_bytes": 100 * 1024**3,
                    }
                ],
                backup_root=str(backup_root),
                user_profile=str(user_prof),
            )

            class _WinLongPathRealpathSimTransport:
                mode_name = "remote_ssh"
                target_label = "SimWinLP"

                def probe(self) -> dict[str, object]:
                    return {"ok": True}

                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    _ = (script, timeout)
                    return CommandResult(0, "explorer", "")

                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    # Simulate Windows ntpath.realpath returning \\?\-prefixed strings on >=260-char or \\?\ paths
                    win_rp_hook = (
                        "import os as _os\n"
                        "_real_rp = _os.path.realpath\n"
                        "def _sim_win_realpath(p, *a, **kw):\n"
                        "    s = str(p)\n"
                        "    clean = s[4:] if s.startswith('\\\\\\\\?\\\\') else s\n"
                        "    resolved = _real_rp(clean, *a, **kw)\n"
                        "    if s.startswith('\\\\\\\\?\\\\') or len(resolved) >= 260:\n"
                        "        return '\\\\\\\\?\\\\' + resolved\n"
                        "    return resolved\n"
                        "_os.path.realpath = _sim_win_realpath\n"
                    )
                    env = {
                        **os.environ,
                        "PATH": os.environ["PATH"] if os.name == "nt" else "",
                        "USERPROFILE": str(user_prof),
                        "APPDATA": str(user_prof / "AppData" / "Roaming"),
                        "PYTHONDONTWRITEBYTECODE": "1",
                        "ALLY_FORCE_WIN_LP": "1",
                    }
                    proc = subprocess.run(
                        [sys.executable, "-B", "-X", "utf8", "-u", "-"],
                        input=win_rp_hook + script,
                        text=True,
                        capture_output=True,
                        timeout=timeout,
                        env=env,
                        check=False,
                    )
                    return CommandResult(proc.returncode, proc.stdout, proc.stderr)

                def upload_file(self, local_path: str | Path, remote_win_path: str, **_kw: object) -> dict[str, object]:
                    dst = Path(remote_win_path)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(local_path, dst)
                    return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}

                def download_file(self, remote_win_path: str, local_path: str | Path, **_kw: object) -> dict[str, object]:
                    src = Path(remote_win_path)
                    dst = Path(local_path)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}

            tx = _WinLongPathRealpathSimTransport()
            deep_segments = [f"SubFolder_Segment_{i}_{'x' * 45}" for i in range(6)]
            deep_rel = "/".join(deep_segments)
            self.assertGreater(len(deep_rel), 280)

            src_upload = root / "local_payload.bin"
            payload_bytes = b"LONG_PATH_TRANSFER_AND_SAVE_RESTORE_PAYLOAD"
            src_upload.write_bytes(payload_bytes)
            pulled_dest = root / "pulled" / "local_payload.bin"

            with (
                mock.patch("ally_companion.features.transfers.discover_environment", return_value=fake_env),
                mock.patch("ally_companion.features.saves.discover_environment", return_value=fake_env),
            ):
                sent = transfers.send_file_to_handheld(
                    tx,
                    local_path=src_upload,
                    root_id="inbox",
                    rel_dir=deep_rel,
                    safety_buffer_bytes=0,
                )
                self.assertTrue(sent["ok"], json.dumps(sent))

                listed = transfers.list_remote_directory(
                    tx,
                    root_id="inbox",
                    rel_path=deep_rel,
                )
                self.assertTrue(listed["ok"], json.dumps(listed))
                self.assertEqual([e["name"] for e in listed["entries"]], ["local_payload.bin"])

                pulled = transfers.pull_file_from_handheld(
                    tx,
                    root_id="inbox",
                    rel_path=f"{deep_rel}/local_payload.bin",
                    local_dest=pulled_dest,
                )
                self.assertTrue(pulled["ok"], json.dumps(pulled))
                self.assertEqual(pulled_dest.read_bytes(), payload_bytes)

                # Save snapshot backup + preview_or_restore_save_snapshot with >260-char nested save file
                deep_save_file = save_game_dir.joinpath(*deep_segments, "SaveSlot_01.sav")
                deep_save_file.parent.mkdir(parents=True, exist_ok=True)
                deep_save_file.write_bytes(b"ORIGINAL_DEEP_SAVE_STATE")

                bkp = saves.run_save_backup(tx, dry_run=False, preferred_data_root=str(backup_root))
                self.assertTrue(bkp["ok"], json.dumps(bkp))
                snaps = saves.list_save_snapshots(tx, preferred_data_root=str(backup_root))
                self.assertTrue(snaps["ok"], json.dumps(snaps))
                snap_id = snaps["snapshots"][0]["snapshot_id"]

                deep_save_file.write_bytes(b"OVERWRITTEN_SAVE_STATE")
                rest = saves.preview_or_restore_save_snapshot(
                    tx,
                    snapshot_id=snap_id,
                    dry_run=False,
                    preferred_data_root=str(backup_root),
                )
                self.assertTrue(rest["ok"], json.dumps(rest))
                self.assertEqual(deep_save_file.read_bytes(), b"ORIGINAL_DEEP_SAVE_STATE")

    def test_long_path_rollback_manifest_record_restore_and_reparse_wrapping(self) -> None:
        from unittest import mock

        import ally_companion.safety as safety_mod

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            seg_part = "deep_rollback_segment_" + ("x" * 24)
            target_dir = root.joinpath(*(f"{seg_part}_{idx}" for idx in range(7)))
            backup_dir = root.joinpath("rollback_vault", *(f"{seg_part}_{idx}" for idx in range(6)))
            target_dir.mkdir(parents=True, exist_ok=True)
            backup_dir.mkdir(parents=True, exist_ok=True)

            long_file = target_dir / "config_settings.ini"
            long_leaf_name = ("mod_archive_asset_" + ("a" * 195)) + ".pak"
            long_leaf_file = target_dir / long_leaf_name
            long_file.write_bytes(b"ORIGINAL_INI_PAYLOAD")
            long_leaf_file.write_bytes(b"ORIGINAL_LONG_LEAF_PAYLOAD")

            self.assertGreaterEqual(len(str(long_file)), 260)
            self.assertGreaterEqual(len(str(long_leaf_file)), 400)
            self.assertGreaterEqual(len(str(backup_dir)), 260)

            long_link = target_dir / "linked_file.ini"
            long_link.symlink_to(long_file)
            self.assertGreaterEqual(len(str(long_link)), 260)

            mirror_dir = root.joinpath("parity_mirror", *(f"{seg_part}_{idx}" for idx in range(6)))
            mirror_dir.mkdir(parents=True, exist_ok=True)
            (mirror_dir / "config_settings.ini").write_bytes(b"ORIGINAL_INI_PAYLOAD")
            (mirror_dir / long_leaf_name).write_bytes(b"ORIGINAL_LONG_LEAF_PAYLOAD")

            with (
                mock.patch.dict(os.environ, {"ALLY_FORCE_WIN_LP": "1"}),
                mock.patch.object(safety_mod, "win_long_path", wraps=safety_mod.win_long_path) as wlp_spy,
            ):
                # 1. _win_io_path prefixes >=260-char Windows drive paths with \\?\
                win_280 = "D:\\" + "\\".join(f"segment_{i:02d}_" + ("w" * 28) for i in range(8)) + "\\mod.dll"
                self.assertGreaterEqual(len(win_280), 280)
                self.assertTrue(str(safety_mod._win_io_path(win_280)).startswith("\\\\?\\D:\\"))

                # 2. _is_link_or_reparse_point & verify_directory_parity wrap >=260-char paths
                self.assertFalse(safety_mod._is_link_or_reparse_point(long_file))
                self.assertTrue(safety_mod._is_link_or_reparse_point(long_link))
                parity = safety_mod.verify_directory_parity(target_dir, mirror_dir)
                self.assertTrue(parity.matched)
                self.assertEqual(parity.source_files, 2)

                long_link.unlink()

                # 3. record_rollback_manifest & restore_rollback_manifest wrap pre-validation + atomic staging
                calls_before_record = wlp_spy.call_count
                manifest_path = safety_mod.record_rollback_manifest(
                    backup_dir,
                    "mod_update",
                    str(target_dir),
                    [long_file, long_leaf_file],
                )
                self.assertGreater(wlp_spy.call_count, calls_before_record)
                self.assertTrue(manifest_path.is_file())

                long_file.write_bytes(b"MUTATED_INI")
                long_leaf_file.write_bytes(b"MUTATED_LONG_LEAF")

                calls_before_restore = wlp_spy.call_count
                restored = safety_mod.restore_rollback_manifest(manifest_path)
                self.assertTrue(restored["ok"])
                self.assertEqual(restored["restored_count"], 2)
                self.assertGreater(wlp_spy.call_count, calls_before_restore)
                self.assertEqual(long_file.read_bytes(), b"ORIGINAL_INI_PAYLOAD")
                self.assertEqual(long_leaf_file.read_bytes(), b"ORIGINAL_LONG_LEAF_PAYLOAD")

    def test_download_paths_and_transports_reject_unc_network_shares(self) -> None:
        from ally_companion.transport.base import validate_download_paths
        from ally_companion.transport.local_windows import LocalWindowsTransport
        from ally_companion.transport.ssh import SshTransport

        with tempfile.TemporaryDirectory() as tmp:
            safe_local = Path(tmp) / "pulled.bin"
            safe_remote = r"D:\AllyCompanion\Inbox\pulled.bin"
            local_tx = LocalWindowsTransport()
            ssh_tx = SshTransport(host="192.168.1.50", ssh_user="player")

            for unc_path in (
                r"\\192.0.2.99\share\file.bin",
                "//192.0.2.99/share/file.bin",
                r"\\?\UNC\192.0.2.99\share\file.bin",
            ):
                with self.assertRaisesRegex(SafetyViolationError, "UNC network paths are blocked"):
                    validate_download_paths(unc_path, safe_local)
                with self.assertRaisesRegex(SafetyViolationError, "UNC network paths are blocked"):
                    validate_download_paths(safe_remote, unc_path)
                with self.assertRaisesRegex(SafetyViolationError, "UNC network paths are blocked"):
                    local_tx.download_file(unc_path, safe_local)
                with self.assertRaisesRegex(SafetyViolationError, "UNC network paths are blocked"):
                    local_tx.download_file(safe_remote, unc_path)
                with self.assertRaisesRegex(SafetyViolationError, "UNC network paths are blocked"):
                    ssh_tx.download_file(unc_path, safe_local)
                with self.assertRaisesRegex(SafetyViolationError, "UNC network paths are blocked"):
                    ssh_tx.download_file(safe_remote, unc_path)

            # Extended-length drive paths (\\?\D:\...) remain valid download sources
            rem_ok, loc_ok = validate_download_paths(r"\\?\D:\AllyCompanion\Inbox\pulled.bin", safe_local)
            self.assertIn("Inbox", rem_ok)
            self.assertEqual(loc_ok, safe_local)


if __name__ == "__main__":
    unittest.main()
