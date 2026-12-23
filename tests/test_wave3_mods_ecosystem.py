from __future__ import annotations

import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ally_companion.config import CompanionConfig, load_config, save_config
from ally_companion.discovery.paths import DiscoveredEnvironment
from ally_companion.features.controller import (
    backup_controller_profiles,
    inspect_controller_profiles,
    list_controller_profile_backups,
    restore_controller_profiles,
)
from ally_companion.features.emudeck import audit_emudeck, backup_emudeck_saves
from ally_companion.features.mods.archive import (
    _parse_7z_slt_listing,
    detect_single_mod_root_prefix,
    extract_mod_archive_to_staging,
    inspect_mod_archive,
    parse_fomod_xml,
    plan_fomod_install,
)
from ally_companion.features.mods.discovery import (
    classify_moddable_games,
    discover_moddable_games,
    is_anti_cheat_protected,
)
from ally_companion.features.mods.engines import (
    apply_mod_profile,
    check_game_update_mod_guard,
    install_mod_via_transport,
    list_installed_mods,
    list_mod_backups,
    list_mod_profiles,
    resolve_mod_folder,
    rollback_mod_backup_via_transport,
    save_mod_profile,
    set_steam_update_on_launch_guard,
    toggle_or_remove_mod_via_transport,
)
from ally_companion.features.mods.search import search_mods
from ally_companion.features.mods.sources import (
    check_nexus_api_key,
    curated_loaders,
    fetch_nexus_mod_info,
    parse_lenient_manifest_json,
    search_smapi_mods,
)
from ally_companion.features.storage import list_installed_games
from ally_companion.features.streaming import (
    build_moonlight_handheld_tips,
    inspect_streaming_and_emulation,
    launch_streaming_app,
)
from ally_companion.features.wake import build_magic_packet, send_wake_on_lan
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import DEFAULT_TRANSFER_CHUNK_SIZE, CommandResult
from ally_companion.transport.local_windows import _staged_copy_with_sha256


class _TempHandheldTransport:
    """Executes real Python scripts and SHA-256 staged uploads against a local temp filesystem."""

    mode_name = "remote_ssh"
    target_label = "Temp Test Handheld"

    def __init__(
        self,
        *,
        ps_stdout: str = "explorer",
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.ps_stdout = ps_stdout
        self.extra_env = dict(extra_env or {})
        self.ps_calls: list[str] = []
        self.py_calls: list[str] = []

    def probe(self) -> dict[str, Any]:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        self.ps_calls.append(script)
        return CommandResult(0, self.ps_stdout, "")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.py_calls.append(script)
        env = {
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "APPDATA": "",
            "LOCALAPPDATA": "",
            **self.extra_env,
        }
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


def _find_7z_creator_tar() -> str:
    bsdtar = shutil.which("bsdtar")
    if bsdtar:
        return bsdtar
    tar_exe = shutil.which("tar")
    if tar_exe:
        ver = subprocess.run([tar_exe, "--version"], capture_output=True, text=True, check=False)
        if "bsdtar" in f"{ver.stdout} {ver.stderr}".lower() or "libarchive" in f"{ver.stdout} {ver.stderr}".lower():
            return tar_exe
    return ""


class TestWave3ModsAndEcosystem(unittest.TestCase):
    def test_fomod_files_condition_flags_and_traversal_rejection(self) -> None:
        fomod_xml = """<?xml version="1.0" encoding="utf-8"?>
<config xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <moduleName>Handheld Overhaul</moduleName>
  <requiredInstallFiles>
    <folder source="00 Core" destination="" />
  </requiredInstallFiles>
  <installSteps>
    <installStep name="Quality">
      <optionalFileGroups>
        <group name="Preset" type="SelectExactlyOne">
          <plugins>
            <plugin name="Balanced 1080p">
              <description>Recommended handheld preset</description>
              <files>
                <file source="01 Balanced\\preset.ini" destination="config/preset.ini" />
              </files>
              <conditionFlags>
                <flag name="tier">balanced</flag>
              </conditionFlags>
              <typeDescriptor><type name="Recommended"/></typeDescriptor>
            </plugin>
            <plugin name="Ultra">
              <description>Desktop GPU preset</description>
              <files>
                <file source="02 Ultra\\preset.ini" destination="config/preset.ini" />
              </files>
              <conditionFlags>
                <flag name="tier">ultra</flag>
              </conditionFlags>
              <typeDescriptor><type name="Optional"/></typeDescriptor>
            </plugin>
          </plugins>
        </group>
        <group name="Addons" type="SelectAny">
          <plugins>
            <plugin name="HUD Scaling">
              <description>Larger handheld HUD text</description>
              <conditionFlags>
                <flag name="hud_patch">on</flag>
              </conditionFlags>
              <typeDescriptor><type name="Optional"/></typeDescriptor>
            </plugin>
          </plugins>
        </group>
      </optionalFileGroups>
    </installStep>
  </installSteps>
  <conditionalFileInstalls>
    <patterns>
      <pattern>
        <dependencies operator="And">
          <flagDependency flag="tier" value="ultra"/>
          <flagDependency flag="hud_patch" value="on"/>
        </dependencies>
        <files>
          <file source="03 Patches/ultra_hud.lua" destination="scripts/ultra_hud.lua"/>
        </files>
      </pattern>
    </patterns>
  </conditionalFileInstalls>
</config>
"""
        members = [
            "fomod/ModuleConfig.xml",
            "00 Core/main.dll",
            "00 Core/sub/helper.lua",
            "01 Balanced/preset.ini",
            "02 Ultra/preset.ini",
            "03 Patches/ultra_hud.lua",
        ]
        parsed = parse_fomod_xml(fomod_xml)
        self.assertEqual(parsed["module_name"], "Handheld Overhaul")
        self.assertEqual(len(parsed["required_install_files"]), 1)
        self.assertTrue(parsed["required_install_files"][0]["is_folder"])
        first_plugin = parsed["steps"][0]["groups"][0]["plugins"][0]
        self.assertEqual(first_plugin["type_descriptor"], "Recommended")
        self.assertEqual(first_plugin["condition_flags"], [{"name": "tier", "value": "balanced"}])

        # Omitted selections defaults cleanly to Recommended plugin without triggering ultra+hud patch
        default_plan = plan_fomod_install(fomod_xml, members)
        self.assertEqual(
            default_plan,
            [
                ("00 Core/main.dll", "main.dll"),
                ("00 Core/sub/helper.lua", "sub/helper.lua"),
                ("01 Balanced/preset.ini", "config/preset.ini"),
            ],
        )

        # Explicit selections choose Ultra + HUD Scaling, activating conditionalFileInstalls
        custom_plan = plan_fomod_install(
            fomod_xml,
            members,
            selections={"Quality": {"Preset": "Ultra", "Addons": ["HUD Scaling"]}},
        )
        self.assertEqual(
            custom_plan,
            [
                ("00 Core/main.dll", "main.dll"),
                ("00 Core/sub/helper.lua", "sub/helper.lua"),
                ("02 Ultra/preset.ini", "config/preset.ini"),
                ("03 Patches/ultra_hud.lua", "scripts/ultra_hud.lua"),
            ],
        )

        # Adversarial FOMOD XML with Zip-Slip destination must raise SafetyViolationError
        evil_xml = (
            '<config><moduleName>Bad</moduleName><requiredInstallFiles>'
            '<file source="00 Core/main.dll" destination="../../Windows/System32/evil.dll"/>'
            "</requiredInstallFiles></config>"
        )
        with self.assertRaises(SafetyViolationError):
            plan_fomod_install(evil_xml, members)

    def test_single_root_flattening_and_7z_safe_archive_handling(self) -> None:
        self.assertEqual(
            detect_single_mod_root_prefix(
                ["LookupAnything/manifest.json", "LookupAnything/LookupAnything.dll"],
                adapter="smapi",
            ),
            "LookupAnything",
        )
        self.assertEqual(
            detect_single_mod_root_prefix(["CelesteMod/everest.yaml", "CelesteMod/Maps/a.bin"], adapter="celeste"),
            "CelesteMod",
        )
        self.assertEqual(
            detect_single_mod_root_prefix(["manifest.json", "FlatMod.dll"], adapter="smapi"),
            "",
        )
        self.assertEqual(
            detect_single_mod_root_prefix(["ModA/manifest.json", "ModB/manifest.json"], adapter="smapi"),
            "",
        )

        # Verify 7z -slt parser blocks symlinks, traversal, and oversized uncompressed payloads
        slt_symlink = (
            "7-Zip 24.08\n----------\n"
            "Path = EvilMod/escape.dll\nSize = 12\nFolder = -\nAttributes = lrwxrwxrwx\n\n"
        )
        with self.assertRaises(SafetyViolationError):
            _parse_7z_slt_listing(slt_symlink, max_bytes=1024 * 1024)

        # How 7-Zip 18.05 on Windows really lists a link, made by Windows' tar and by 7-Zip itself.
        for attributes in ("A lrw-rw-rw-", "AL"):
            with self.subTest(attributes), self.assertRaisesRegex(SafetyViolationError, "contains a link"):
                _parse_7z_slt_listing(
                    f"7-Zip 18.05\n----------\nPath = bad_link.dll\nSize = 10\nAttributes = {attributes}\n\n", max_bytes=2048)
        plain = "\n\n".join(f"Path = {n}\nSize = 2\nAttributes = {a}" for n, a in (
            ("Mod", "D"), ("Mod/lib", "D drwxr-xr-x"), ("Mod/a.dll", "A"), ("Mod/b.dll", "RHSA"), ("Mod/lib/c.dll", "A -rw-rw-rw-")))
        self.assertEqual(
            _parse_7z_slt_listing(f"----------\n{plain}\n", max_bytes=2048)[0], ["Mod/a.dll", "Mod/b.dll", "Mod/lib/c.dll"])

        slt_oversized = (
            "7-Zip 24.08\n----------\n"
            "Path = HugeMod/blob.pak\nSize = 5000\nFolder = -\nAttributes = A\n\n"
        )
        with self.assertRaises(SafetyViolationError):
            _parse_7z_slt_listing(slt_oversized, max_bytes=2048)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dummy_7z = root / "missing_tool.7z"
            dummy_7z.write_bytes(b"7z\xbc\xaf'\x1c")
            with (
                mock.patch("ally_companion.features.mods.archive._find_7z_unpackers", return_value=[]),
                self.assertRaisesRegex(SafetyViolationError, r"could not be opened.*as a \.zip file"),
            ):
                inspect_mod_archive(dummy_7z)

            tar_creator = _find_7z_creator_tar()
            if tar_creator:
                src_tree = root / "src_7z"
                mod_sub = src_tree / "SevenZipMod"
                mod_sub.mkdir(parents=True)
                (mod_sub / "manifest.json").write_text('{"Name":"SevenZipMod"}', encoding="utf-8")
                (mod_sub / "SevenZipMod.dll").write_bytes(b"MZ_FAKE_DLL_PAYLOAD")

                valid_7z = root / "SevenZipMod-1.0.7z"
                subprocess.run(
                    [tar_creator, "--format", "7zip", "-cf", str(valid_7z), "-C", str(src_tree), "SevenZipMod"],
                    check=True,
                )
                info = inspect_mod_archive(valid_7z)
                self.assertEqual(info["format"], "7z")
                self.assertEqual(info["file_count"], 2)
                self.assertIn("SevenZipMod/manifest.json", info["members"])

                # Enforce max_bytes cap BEFORE extracting .7z
                with self.assertRaises(SafetyViolationError):
                    extract_mod_archive_to_staging(valid_7z, root / "cap_fail", max_bytes=10)

                extracted = extract_mod_archive_to_staging(valid_7z, root / "out_7z")
                self.assertEqual(len(extracted), 2)
                self.assertTrue((root / "out_7z" / "SevenZipMod" / "SevenZipMod.dll").is_file())

                # Symlink inside real .7z archive must be blocked during pre-inspection
                sym_tree = root / "sym_src"
                sym_tree.mkdir()
                (sym_tree / "bad_link.dll").symlink_to("../outside")
                sym_7z = root / "symlink.7z"
                subprocess.run(
                    [tar_creator, "--format", "7zip", "-cf", str(sym_7z), "-C", str(sym_tree), "bad_link.dll"],
                    check=True,
                )
                with self.assertRaises(SafetyViolationError):
                    inspect_mod_archive(sym_7z)

    def test_lenient_smapi_manifest_versioned_smapi_api_and_catalog_clients(self) -> None:
        raw_manifest = (
            "\ufeff{\n"
            '  // Primary SMAPI manifest with comments and URL containing //\n'
            '  "Name": "Lookup Anything",\n'
            '  "Author": "Pathoschild",\n'
            '  "Version": { "MajorVersion": 1, "MinorVersion": 45, "PatchVersion": 0, },\n'
            '  "UniqueId": "Pathoschild.LookupAnything",\n'
            '  /* Block comment with trailing comma below */\n'
            '  "HomePage": "https://smapi.io/mods//lookup-anything",\n'
            '  "UpdateKeys": [ "Nexus:541", "GitHub:Pathoschild/StardewMods", ],\n'
            "}\n"
        )
        manifest = parse_lenient_manifest_json(raw_manifest)
        self.assertEqual(manifest["UniqueID"], "Pathoschild.LookupAnything")
        self.assertEqual(manifest["Version"], "1.45.0")
        self.assertEqual(manifest["HomePage"], "https://smapi.io/mods//lookup-anything")
        self.assertEqual(len(manifest["UpdateKeys"]), 2)

        captured_bodies: list[dict[str, Any]] = []

        def _fake_urlopen(req: Any, timeout: int = 15) -> io.BytesIO:
            if req.data:
                captured_bodies.append(json.loads(req.data.decode("utf-8")))
                return io.BytesIO(
                    json.dumps([
                        {
                            "id": "Pathoschild.LookupAnything",
                            "suggestedUpdate": {"version": "1.46.0", "url": "https://www.nexusmods.com/stardewvalley/mods/541"},
                        },
                        {
                            "id": "Pathoschild.ContentPatcher",
                            "suggestedUpdate": {"version": "2.4.0", "url": "https://www.nexusmods.com/stardewvalley/mods/1915"},
                        },
                    ]).encode("utf-8")
                )
            url = req.full_url
            if "users/validate.json" in url:
                return io.BytesIO(json.dumps({"name": "HandheldPlayer", "is_premium": False}).encode("utf-8"))
            if "/games/stardewvalley/mods/541.json" in url:
                return io.BytesIO(
                    json.dumps({
                        "name": "Lookup Anything",
                        "summary": "Live info tooltip",
                        "version": "1.46.0",
                        "author": "Pathoschild",
                        "endorsement_count": 42000,
                    }).encode("utf-8")
                )
            return io.BytesIO(b"{}")

        with mock.patch("ally_companion.features.mods.sources.urllib.request.urlopen", side_effect=_fake_urlopen):
            # Backwards-compatible list[str]
            legacy_out = search_smapi_mods(["Pathoschild.LookupAnything"])
            self.assertEqual(captured_bodies[0]["mods"][0]["installedVersion"], "0.0.1")
            self.assertTrue(legacy_out[0]["has_update"])

            # Version-aware list[dict] compares real installedVersion against suggestedUpdate
            ver_out = search_smapi_mods([
                {"id": "Pathoschild.LookupAnything", "installedVersion": "1.45.0"},
                {"id": "Pathoschild.ContentPatcher", "installedVersion": "2.4.0"},
            ])
            by_id = {m["id"]: m for m in ver_out}
            self.assertTrue(by_id["Pathoschild.LookupAnything"]["has_update"])
            self.assertFalse(by_id["Pathoschild.ContentPatcher"]["has_update"])

            self.assertFalse(check_nexus_api_key("")["configured"])
            key_info = check_nexus_api_key("sample_token_value")
            self.assertTrue(key_info["valid"])
            self.assertEqual(key_info["name"], "HandheldPlayer")

            mod_meta = fetch_nexus_mod_info("stardewvalley", 541, "sample_token_value")
            self.assertEqual(mod_meta["version"], "1.46.0")
            self.assertEqual(mod_meta["mod_url"], "https://www.nexusmods.com/stardewvalley/mods/541")

        curated_all = curated_loaders("all")
        repos = {c["repo"] for c in curated_all}
        self.assertEqual(
            repos,
            {
                "Pathoschild/SMAPI", "ethangreen-dev/lovely-injector", "EverestAPI/Everest", "BepInEx/BepInEx",
                "TheMulhima/Lumafly",
            },
        )

    def test_multi_device_config_custom_targets_and_appdata_mod_folders(self) -> None:
        self.assertEqual(
            resolve_mod_folder(
                r"C:\Steam\steamapps\common\Baldurs Gate 3",
                "bg3",
                localappdata=r"C:\Users\Player\AppData\Local",
            ),
            r"C:\Users\Player\AppData\Local\Larian Studios\Baldur's Gate 3\Mods",
        )
        self.assertEqual(
            resolve_mod_folder(
                r"C:\Steam\steamapps\common\Balatro",
                "balatro",
                appdata=r"C:\Users\Player\AppData\Roaming",
            ),
            r"C:\Users\Player\AppData\Roaming\Balatro\Mods",
        )
        # Deterministic fallback when env vars are absent
        self.assertEqual(resolve_mod_folder(r"C:\Games\Balatro", "balatro"), r"C:\Games\Balatro\Mods")

        with tempfile.TemporaryDirectory() as tmp_cfg:
            prev = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = tmp_cfg
            try:
                cfg = CompanionConfig()
                cfg.upsert_device(
                    device_id="ally-x",
                    name="Living Room Ally X",
                    mode="remote_ssh",
                    host="192.168.1.40",
                    ssh_user="PlayerOne",
                    port=22,
                )
                cfg.upsert_device(
                    device_id="legion-go",
                    name="Travel Handheld",
                    mode="remote_ssh",
                    host="192.168.1.88",
                    ssh_user="PlayerTwo",
                    port=2222,
                    activate=False,
                )
                self.assertEqual(len(cfg.get_devices()), 2)
                self.assertEqual(cfg.active_device_id, "ally-x")
                self.assertEqual(cfg.host, "192.168.1.40")
                self.assertEqual(cfg.port, 22)

                cfg.select_device("legion-go")
                self.assertEqual(cfg.active_device_id, "legion-go")
                self.assertEqual(cfg.host, "192.168.1.88")
                self.assertEqual(cfg.ssh_user, "PlayerTwo")
                self.assertEqual(cfg.port, 2222)

                cfg.add_custom_mod_target("Indie Sandbox", r"D:\Games\IndieSandbox", adapter="bepinex")
                save_config(cfg)

                reloaded = load_config()
                self.assertEqual(reloaded.active_device_id, "legion-go")
                self.assertEqual(reloaded.host, "192.168.1.88")
                self.assertEqual(len(reloaded.custom_mod_targets or []), 1)
                self.assertTrue(reloaded.remove_custom_mod_target("Indie Sandbox"))
                self.assertEqual(reloaded.custom_mod_targets, [])
            finally:
                if prev is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev

    def test_transport_mod_install_toggle_remove_rollback_profiles_and_buildid_guard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam_lib = root / "SteamLib"
            sa = steam_lib / "steamapps"
            stardew_dir = sa / "common" / "Stardew Valley"
            stardew_dir.mkdir(parents=True)
            acf_path = sa / "appmanifest_413150.acf"
            acf_path.write_text(
                '"AppState"\n{\n\t"appid"\t\t"413150"\n\t"name"\t\t"Stardew Valley"\n'
                '\t"installdir"\t\t"Stardew Valley"\n\t"buildid"\t\t"1400111"\n'
                '\t"AutoUpdateBehavior"\t\t"0"\n}\n',
                encoding="utf-8",
            )
            backup_root = root / "AllyCompanion"

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(steam_lib),
                steam_libraries=[str(steam_lib)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[
                    {"letter": "D", "root": "D:\\", "fs": "exFAT", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3},
                ],
                backup_root=str(backup_root),
                user_profile=str(root / "User"),
            )
            transport = _TempHandheldTransport()

            # Build v1 and v2 single-root zips plus a second mod zip
            v1_zip = root / "LookupAnything-1.44.0.zip"
            with zipfile.ZipFile(v1_zip, "w") as zf:
                zf.writestr("LookupAnything/manifest.json", '{"Name":"Lookup","Version":"1.44.0"}')
                zf.writestr("LookupAnything/LookupAnything.dll", b"DLL_V1_BYTES")

            v2_zip = root / "LookupAnything-1.45.0.zip"
            with zipfile.ZipFile(v2_zip, "w") as zf:
                zf.writestr("LookupAnything/manifest.json", '{"Name":"Lookup","Version":"1.45.0"}')
                zf.writestr("LookupAnything/LookupAnything.dll", b"DLL_V2_BYTES_NEW")

            second_zip = root / "ContentPatcher-2.4.0.zip"
            with zipfile.ZipFile(second_zip, "w") as zf:
                zf.writestr("ContentPatcher/manifest.json", '{"Name":"CP","Version":"2.4.0"}')

            with mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=fake_env):
                preview = install_mod_via_transport(
                    transport,
                    v1_zip,
                    game_id="413150",
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    dry_run=True,
                )
                self.assertTrue(preview["dry_run"])
                self.assertEqual(preview["mod_name"], "LookupAnything")
                self.assertEqual(preview["file_count"], 2)

                res_v1 = install_mod_via_transport(
                    transport,
                    v1_zip,
                    game_id="413150",
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    dry_run=False,
                )
                self.assertTrue(res_v1["ok"])
                # Single-root flattening prevents Mods/LookupAnything-1.44.0/LookupAnything/...
                dll_target = stardew_dir / "Mods" / "LookupAnything" / "LookupAnything.dll"
                self.assertTrue(dll_target.is_file())
                self.assertEqual(dll_target.read_bytes(), b"DLL_V1_BYTES")
                self.assertFalse((stardew_dir / "Mods" / "LookupAnything-1.44.0").exists())
                # Staging zip must be cleaned up automatically
                staging_dir = backup_root / ".ally_staging"
                self.assertEqual(list(staging_dir.glob("*.zip")) if staging_dir.is_dir() else [], [])

                # Install v2 -> overwrites v1 and records SHA-256 overwrite backup
                res_v2 = install_mod_via_transport(
                    transport,
                    v2_zip,
                    game_id="413150",
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    dry_run=False,
                )
                self.assertTrue(bool(res_v2["backup_id"]))
                self.assertEqual(dll_target.read_bytes(), b"DLL_V2_BYTES_NEW")

                backups = list_mod_backups(transport)
                self.assertEqual(len(backups["backups"]), 1)
                overwrite_bid = backups["backups"][0]["backup_id"]

                # Tampered backup payload must abort rollback before overwriting target
                bfiles_dir = backup_root / "ModBackups" / overwrite_bid / "files"
                first_bak = min(bfiles_dir.iterdir())
                orig_bak_bytes = first_bak.read_bytes()
                first_bak.write_bytes(b"CORRUPTED_BYTES")
                with self.assertRaisesRegex(SafetyViolationError, "A file in this backup is damaged"):
                    rollback_mod_backup_via_transport(transport, backup_id=overwrite_bid, dry_run=False)
                self.assertEqual(dll_target.read_bytes(), b"DLL_V2_BYTES_NEW")

                # Restore authentic backup bytes and roll back cleanly to v1
                first_bak.write_bytes(orig_bak_bytes)
                rb_res = rollback_mod_backup_via_transport(transport, backup_id=overwrite_bid, dry_run=False)
                self.assertTrue(rb_res["ok"])
                self.assertEqual(dll_target.read_bytes(), b"DLL_V1_BYTES")

                # Install second mod, save profile "CoOp", disable LookupAnything, then re-apply "CoOp"
                install_mod_via_transport(
                    transport,
                    second_zip,
                    game_id="413150",
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    dry_run=False,
                )
                save_mod_profile(
                    transport,
                    game_id="413150",
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    profile_name="CoOp",
                )

                toggle_or_remove_mod_via_transport(
                    transport,
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    mod_name="LookupAnything",
                    action="disable",
                )
                self.assertFalse((stardew_dir / "Mods" / "LookupAnything").exists())
                self.assertTrue((stardew_dir / "Mods.disabled" / "LookupAnything").is_dir())

                prof_apply = apply_mod_profile(
                    transport,
                    game_id="413150",
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    profile_name="CoOp",
                    dry_run=False,
                )
                self.assertTrue(prof_apply["ok"])
                self.assertTrue(prof_apply["pre_switch_profile"].startswith("pre_switch_"))
                self.assertTrue((stardew_dir / "Mods" / "LookupAnything").is_dir())
                listed_profs = list_mod_profiles(transport, game_id="413150")
                self.assertGreaterEqual(len(listed_profs["profiles"]), 2)

                # Remove LookupAnything -> backs up and deletes, then rollback restores it
                rem_res = toggle_or_remove_mod_via_transport(
                    transport,
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    mod_name="LookupAnything",
                    action="remove",
                )
                self.assertFalse((stardew_dir / "Mods" / "LookupAnything").exists())
                rollback_mod_backup_via_transport(transport, backup_id=rem_res["backup_id"], dry_run=False)
                self.assertEqual(dll_target.read_bytes(), b"DLL_V1_BYTES")
                self.assertEqual(len(list_installed_mods(transport, str(stardew_dir), "smapi")["mods"]), 2)

                # Steam buildid update guard + AutoUpdateBehavior guard
                guard0 = check_game_update_mod_guard(
                    transport,
                    appid="413150",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                )
                self.assertFalse(guard0["buildid_changed"])
                self.assertEqual(guard0["current_buildid"], "1400111")

                # Simulate Steam downloading a patch (buildid 1400111 -> 1500999)
                acf_path.write_text(
                    acf_path.read_text(encoding="utf-8").replace("1400111", "1500999"),
                    encoding="utf-8",
                )
                guard1 = check_game_update_mod_guard(
                    transport,
                    appid="413150",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                )
                self.assertTrue(guard1["buildid_changed"])
                self.assertEqual(guard1["previous_buildid"], "1400111")
                self.assertEqual(guard1["current_buildid"], "1500999")
                self.assertIn("1500999", guard1["warning"])

                guard_ack = check_game_update_mod_guard(
                    transport,
                    appid="413150",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    acknowledge=True,
                )
                self.assertFalse(guard_ack["buildid_changed"])

                # Block .acf edit while Steam is running
                running_steam_tr = _TempHandheldTransport(ps_stdout="explorer,steam")
                with self.assertRaisesRegex(SafetyViolationError, "Steam is currently running"):
                    set_steam_update_on_launch_guard(running_steam_tr, acf_path=str(acf_path), enable=True, dry_run=False)

                upd_acf = set_steam_update_on_launch_guard(transport, acf_path=str(acf_path), enable=True, dry_run=False)
                self.assertTrue(upd_acf["ok"])
                self.assertEqual(upd_acf["target_value"], "1")
                self.assertTrue(Path(str(acf_path) + ".ally_companion.bak").is_file())
                self.assertIn('"AutoUpdateBehavior"\t\t"1"', acf_path.read_text(encoding="utf-8"))

    def test_on_disk_anticheat_binary_lock_and_live_service_exclusions(self) -> None:
        self.assertTrue(is_anti_cheat_protected("Helldivers 2"))
        self.assertTrue(is_anti_cheat_protected("Dead by Daylight"))
        self.assertTrue(is_anti_cheat_protected("Tom Clancy's Rainbow Six Siege"))
        # Single-player/co-op moddable games are not hard-locked by title alone
        self.assertFalse(is_anti_cheat_protected("ELDEN RING"))

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam_lib = root / "Steam"
            sa = steam_lib / "steamapps"
            unknown_eac_game = sa / "common" / "MysteryArena"
            (unknown_eac_game / "EasyAntiCheat").mkdir(parents=True)
            (unknown_eac_game / "EasyAntiCheat" / "EasyAntiCheat_EOS.exe").write_bytes(b"EAC_BIN")
            (sa / "appmanifest_777777.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"777777"\n\t"name"\t\t"Mystery Arena"\n'
                '\t"installdir"\t\t"MysteryArena"\n\t"SizeOnDisk"\t\t"100"\n}\n',
                encoding="utf-8",
            )

            clean_game = sa / "common" / "CleanIndie"
            clean_game.mkdir(parents=True)
            (clean_game / "CleanIndie.exe").write_bytes(b"GAME_BIN")
            (sa / "appmanifest_888888.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"888888"\n\t"name"\t\t"Clean Indie"\n'
                '\t"installdir"\t\t"CleanIndie"\n\t"SizeOnDisk"\t\t"100"\n}\n',
                encoding="utf-8",
            )

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(steam_lib),
                steam_libraries=[str(steam_lib)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 50 * 1024**3, "total_bytes": 256 * 1024**3}],
                backup_root=str(root / "AllyCompanion"),
                user_profile=str(root / "User"),
            )
            transport = _TempHandheldTransport()

            with mock.patch("ally_companion.features.storage.discover_environment", return_value=fake_env):
                inv = list_installed_games(transport)
                by_id = {g["id"]: g for g in inv["games"]}
                self.assertTrue(by_id["777777"]["has_anticheat_binaries"])
                self.assertFalse(by_id["888888"]["has_anticheat_binaries"])

                discovered = discover_moddable_games(transport)
                self.assertEqual([g["name"] for g in discovered["active"]], ["Clean Indie"])
                self.assertEqual([g["name"] for g in discovered["excluded"]], ["Mystery Arena"])
                self.assertTrue(discovered["excluded"][0]["anti_cheat_protected"])

            # Direct classify_moddable_games also honors has_anticheat_binaries
            classified = classify_moddable_games([
                {"id": "1", "name": "Unlisted Shooter", "install_dir": r"D:\Games\Shooter", "has_anticheat_binaries": True},
            ])
            self.assertEqual(len(classified["active"]), 0)
            self.assertTrue(classified["excluded"][0]["anti_cheat_protected"])

            # install_mod_via_transport blocks unknown game when EasyAntiCheat binaries exist locally or remotely
            mod_zip = root / "TestMod.zip"
            with zipfile.ZipFile(mod_zip, "w") as zf:
                zf.writestr("TestMod/mod.dll", b"payload")
            with self.assertRaisesRegex(SafetyViolationError, "(?i)anti-cheat"):
                install_mod_via_transport(
                    transport,
                    mod_zip,
                    game_id="777777",
                    game_name="Mystery Arena",
                    install_dir=str(unknown_eac_game),
                    dry_run=True,
                )

            class _RemoteOnlyEacTransport(_TempHandheldTransport):
                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    return CommandResult(0, json.dumps({"has_anticheat": True, "appdata": "", "localappdata": ""}), "")

            with self.assertRaisesRegex(SafetyViolationError, "Anti-cheat protection was found"):
                install_mod_via_transport(
                    _RemoteOnlyEacTransport(),
                    mod_zip,
                    game_id="777777",
                    game_name="Mystery Arena",
                    install_dir=r"D:\SteamLibrary\steamapps\common\MysteryArena",
                    dry_run=True,
                )

    def test_controller_profile_backup_and_restore_touches_zero_driver_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_profile = root / "UserProfile"
            steam_root = root / "Steam"
            backup_root = root / "AllyCompanion"

            steam_cc = steam_root / "userdata" / "987654" / "config" / "controller_configs"
            steam_cc.mkdir(parents=True)
            vdf_orig = b'"controller_mappings"\n{\n\t"title"\t"Gamepad Gyro"\n}\n'
            (steam_cc / "workshop_413150.vdf").write_bytes(vdf_orig)
            # Decoy .sys file inside user folder must never be backed up or restored
            (steam_cc / "decoy_driver.sys").write_bytes(b"DRIVER_BINARY_MUST_SKIP")

            ac_exported = user_profile / "Documents" / "ArmouryCrateProfiles"
            ac_exported.mkdir(parents=True)
            ac_orig = b'{"profile":"Handheld15W","backPaddles":["M1","M2"]}'
            (ac_exported / "ally_gamepad.json").write_bytes(ac_orig)

            # Decoy OEM internal AppData\Local\ASUS folder must never be touched
            oem_internal = user_profile / "AppData" / "Local" / "ASUS" / "ArmouryCrate"
            oem_internal.mkdir(parents=True)
            (oem_internal / "internal_service.json").write_bytes(b"DO_NOT_TOUCH")

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(steam_root),
                steam_libraries=[str(steam_root)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "D", "root": "D:\\", "fs": "exFAT", "free_bytes": 50 * 1024**3, "total_bytes": 128 * 1024**3}],
                backup_root=str(backup_root),
                user_profile=str(user_profile),
            )
            transport = _TempHandheldTransport(extra_env={"USERPROFILE": str(user_profile)})

            with mock.patch("ally_companion.features.controller.discover_environment", return_value=fake_env):
                inspected = inspect_controller_profiles(transport)
                self.assertTrue(inspected["ok"])
                self.assertEqual(inspected["total_files"], 2)

                bak = backup_controller_profiles(transport, dry_run=False)
                self.assertTrue(bak["ok"])
                self.assertEqual(bak["total_files"], 2)
                zip_p = Path(bak["archive_path"])
                self.assertTrue(zip_p.is_file())
                with zipfile.ZipFile(zip_p, "r") as zf:
                    names = zf.namelist()
                    self.assertIn("manifest.json", names)
                    self.assertFalse(any(n.endswith(".sys") for n in names))
                    self.assertFalse(any("internal_service" in n for n in names))

                # Block restore while ArmouryCrateSE or Steam UI is open
                busy_tr = _TempHandheldTransport(
                    ps_stdout="explorer,ArmouryCrateSE",
                    extra_env={"USERPROFILE": str(user_profile)},
                )
                with self.assertRaisesRegex(SafetyViolationError, "Close Steam and handheld control apps"):
                    restore_controller_profiles(busy_tr, archive_name=bak["archive_name"], dry_run=False)

                # Block any override pointing at Windows drivers or AppData\Local\ASUS
                for forbidden_override in (
                    r"C:\Windows\System32\drivers",
                    r"C:\Program Files\ASUS\Armoury Crate SE",
                    str(oem_internal),
                ):
                    with self.assertRaises(SafetyViolationError):
                        restore_controller_profiles(
                            transport,
                            archive_name=bak["archive_name"],
                            target_overrides={"Armoury Crate Exported Profiles": forbidden_override},
                            dry_run=True,
                        )

                # Modify user profile files, then restore and verify pre_restore_<stamp>.zip creation
                (ac_exported / "ally_gamepad.json").write_bytes(b'{"profile":"corrupted"}')
                (steam_cc / "workshop_413150.vdf").unlink()

                rest = restore_controller_profiles(transport, archive_name=bak["archive_name"], dry_run=False)
                self.assertTrue(rest["ok"])
                self.assertTrue(rest["pre_restore_archive"].startswith("pre_restore_"))
                self.assertEqual((ac_exported / "ally_gamepad.json").read_bytes(), ac_orig)
                self.assertEqual((steam_cc / "workshop_413150.vdf").read_bytes(), vdf_orig)

                listed = list_controller_profile_backups(transport)
                self.assertEqual(len(listed["archives"]), 2)

    def test_emudeck_audit_syncthing_conflicts_saves_and_streaming_helpers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_prof = root / "User"
            emu_root = root / "Emulation"
            backup_root = root / "AllyCompanion"

            ps1_dir = user_prof / "AppData" / "Roaming" / "EmuDeck"
            ps1_dir.mkdir(parents=True)
            (ps1_dir / "settings.ps1").write_text('$emulationPath = "D:\\Emulation"\n', encoding="utf-8")

            es_cfg_dir = user_prof / "EmuDeck" / "EmulationStation-DE" / "ES-DE" / "settings"
            es_cfg_dir.mkdir(parents=True)
            (es_cfg_dir / "es_settings.xml").write_text(
                '<?xml version="1.0"?><config><string name="ROMDirectory" value="D:\\Emulation\\roms"/></config>',
                encoding="utf-8",
            )

            snes_dir = emu_root / "roms" / "snes"
            (snes_dir / "media").mkdir(parents=True)
            (snes_dir / "ChronoTrigger.sfc").write_bytes(b"ROM1")
            (snes_dir / "SuperMetroid.sfc").write_bytes(b"ROM2")
            (snes_dir / "metadata.txt").write_text("ignored metadata", encoding="utf-8")
            (snes_dir / "media" / "boxart.png").write_bytes(b"IGNORED_ART")
            (snes_dir / "gamelist.xml").write_text("<?xml version='1.0'?><gameList><game/></gameList>", encoding="utf-8")

            gba_dir = emu_root / "roms" / "gba"
            gba_dir.mkdir(parents=True)
            (gba_dir / "MinishCap.gba").write_bytes(b"ROM3")
            (gba_dir / "gamelist.xml").write_text("<gameList><broken_unclosed>", encoding="utf-8")

            ra_saves = emu_root / "saves" / "retroarch" / "saves"
            ra_saves.mkdir(parents=True)
            (ra_saves / "ChronoTrigger.srm").write_bytes(b"AUTHENTIC_SAVE_DATA")
            (ra_saves / "ChronoTrigger.sync-conflict-20261221-153000-ABCDEFG.srm").write_bytes(b"CONFLICT_SAVE_DATA")

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[str(emu_root)],
                volumes=[{"letter": "D", "root": "D:\\", "fs": "exFAT", "free_bytes": 60 * 1024**3, "total_bytes": 256 * 1024**3}],
                backup_root=str(backup_root),
                user_profile=str(user_prof),
            )
            transport = _TempHandheldTransport(
                ps_stdout=json.dumps({"ok": True, "app_id": "moonlight", "launched": "Moonlight.exe", "method": "scheduled_task_session1"}),
                extra_env={"USERPROFILE": str(user_prof), "APPDATA": str(user_prof / "AppData" / "Roaming")},
            )

            with mock.patch("ally_companion.features.emudeck.discover_environment", return_value=fake_env):
                audit = audit_emudeck(transport)
                self.assertTrue(audit["ok"])
                self.assertEqual(audit["configured_ps1_roots"], [r"D:\Emulation"])
                self.assertEqual(audit["configured_es_de_roots"], [r"D:\Emulation"])
                self.assertEqual(audit["rom_counts"], {"gba": 1, "snes": 2})
                self.assertEqual(audit["total_roms"], 3)
                self.assertEqual(audit["valid_gamelists"], 1)
                self.assertEqual(len(audit["invalid_gamelists"]), 1)
                self.assertEqual(len(audit["syncthing_conflicts"]), 1)
                self.assertIn("sync-conflict", audit["syncthing_conflicts"][0]["filename"])
                self.assertTrue(any("Syncthing" in w for w in audit["warnings"]))

                emu_bak = backup_emudeck_saves(transport, dry_run=False)
                self.assertTrue(emu_bak["ok"])
                self.assertEqual(emu_bak["files"], 2)
                self.assertTrue(Path(emu_bak["zip_path"]).is_file())

            # Streaming Moonlight 1080p/120Hz read-only guidance + strict Session 1 launch allowlist
            tips = build_moonlight_handheld_tips({"fps": 60, "bitrate": 10000, "width": 2560, "height": 1440})
            self.assertEqual(len(tips), 3)

            stream_state = inspect_streaming_and_emulation(transport, emulation_roots=[str(emu_root)])
            self.assertIn("preflight", stream_state)

            for disallowed_app in ("cmd.exe", "powershell", "moonlight; calc", "regedit"):
                with self.assertRaises(SafetyViolationError):
                    launch_streaming_app(transport, disallowed_app)

            launched = launch_streaming_app(transport, "moonlight")
            self.assertTrue(launched["ok"])
            self.assertIn("Register-ScheduledTask", transport.ps_calls[-1])
            self.assertIn("-LogonType Interactive", transport.ps_calls[-1])

    def test_wake_on_lan_mac_and_rfc1918_validation_plus_magic_packet(self) -> None:
        for bad_mac in (
            "",
            "00:00:00:00:00:00",
            "FF:FF:FF:FF:FF:FF",
            "AA:BB:CC:DD:EE",
            "AA:BB:CC:DD:EE:GG",
            "AABBCCDDEEFF",
        ):
            with self.assertRaises(SafetyViolationError):
                build_magic_packet(bad_mac)

        # Public, CGNAT, multicast, unspecified, IPv6, and hostname targets must be blocked
        for bad_ip in (
            "8.8.8.8",
            "1.1.1.1",
            "203.0.113.10",
            "100.64.0.5",
            "224.0.0.1",
            "0.0.0.0",
            "::1",
            "desktop.local",
        ):
            with self.assertRaises(SafetyViolationError):
                send_wake_on_lan("A1:B2:C3:D4:E5:F6", broadcast_ip=bad_ip)

        with self.assertRaises(SafetyViolationError):
            send_wake_on_lan("A1:B2:C3:D4:E5:F6", broadcast_ip="192.168.1.255", port=70000)

        # Verify actual 102-byte UDP magic packet transmission to a bound localhost socket
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as listener:
            listener.bind(("127.0.0.1", 0))
            listener.settimeout(3.0)
            bound_port = listener.getsockname()[1]

            res = send_wake_on_lan("a1-b2-c3-d4-e5-f6", broadcast_ip="127.0.0.1", port=bound_port)
            received, _addr = listener.recvfrom(256)

        self.assertTrue(res["ok"])
        self.assertEqual(res["mac_address"], "A1:B2:C3:D4:E5:F6")
        self.assertEqual(res["bytes_sent"], 102)
        self.assertEqual(len(received), 102)
        self.assertEqual(received[:6], b"\xff" * 6)
        self.assertEqual(received[6:], bytes.fromhex("A1B2C3D4E5F6") * 16)


    def test_bg3_cyberpunk_bepinex_archive_layouts_emudeck_junction_dedup_and_uwp_controller_roundtrip(self) -> None:
        # 1. Multi-file BG3 (.pak + info.json & wrapped <Mod>/<Mod>.pak), Cyberpunk (archive/pc/mod/*.archive + .xl & flat),
        # BepInEx (BepInEx/plugins/<Mod>/<Mod>.dll), plus __MACOSX / .DS_Store stripping
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            user_prof = root / "User"
            localappdata = user_prof / "AppData" / "Local"
            appdata = user_prof / "AppData" / "Roaming"
            backup_root = root / "AllyCompanion"
            for d in (localappdata, appdata, backup_root):
                d.mkdir(parents=True, exist_ok=True)

            bg3_dir = root / "Games" / "Baldurs Gate 3"
            cp_dir = root / "Games" / "Cyberpunk 2077"
            ror_dir = root / "Games" / "Risk of Rain 2"
            for gd in (bg3_dir, cp_dir, ror_dir):
                gd.mkdir(parents=True, exist_ok=True)

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 512 * 1024**3}],
                backup_root=str(backup_root),
                user_profile=str(user_prof),
            )
            tx = _TempHandheldTransport(
                extra_env={
                    "USERPROFILE": str(user_prof),
                    "LOCALAPPDATA": str(localappdata),
                    "APPDATA": str(appdata),
                }
            )

            bg3_flat_zip = root / "BetterUI-2.0.zip"
            with zipfile.ZipFile(bg3_flat_zip, "w") as zf:
                zf.writestr("BetterUI.pak", b"BG3_PAK_FLAT")
                zf.writestr("info.json", '{"Mods":[{"Name":"BetterUI"}]}')
                zf.writestr("__MACOSX/._BetterUI.pak", b"APPLE_JUNK")

            bg3_wrapped_zip = root / "CarryWeight-1.1.zip"
            with zipfile.ZipFile(bg3_wrapped_zip, "w") as zf:
                zf.writestr("CarryWeight/CarryWeight.pak", b"BG3_PAK_WRAPPED")
                zf.writestr("CarryWeight/info.json", '{"Mods":[{"Name":"CarryWeight"}]}')
                zf.writestr(".DS_Store", b"DS_JUNK")

            cp_prefixed_zip = root / "PanamOutfit-1.0.zip"
            with zipfile.ZipFile(cp_prefixed_zip, "w") as zf:
                zf.writestr("archive/pc/mod/PanamOutfit.archive", b"CP_ARCHIVE_1")
                zf.writestr("archive/pc/mod/PanamOutfit.archive.xl", b"CP_XL_1")

            cp_flat_zip = root / "NovaLUT-4.0.zip"
            with zipfile.ZipFile(cp_flat_zip, "w") as zf:
                zf.writestr("NovaLUT.archive", b"CP_FLAT_ARCHIVE")
                zf.writestr("NovaLUT.archive.xl", b"CP_FLAT_XL")

            bep_zip = root / "RiskMod-1.2.zip"
            with zipfile.ZipFile(bep_zip, "w") as zf:
                zf.writestr("BepInEx/plugins/RiskMod/RiskMod.dll", b"BEPINEX_DLL")

            with mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=fake_env):
                install_mod_via_transport(
                    tx, bg3_flat_zip, game_id="1086940", game_name="Baldur's Gate 3",
                    install_dir=str(bg3_dir), adapter="bg3", dry_run=False,
                )
                install_mod_via_transport(
                    tx, bg3_wrapped_zip, game_id="1086940", game_name="Baldur's Gate 3",
                    install_dir=str(bg3_dir), adapter="bg3", dry_run=False,
                )
                bg3_mods_root = localappdata / "Larian Studios" / "Baldur's Gate 3" / "Mods"
                self.assertEqual((bg3_mods_root / "BetterUI.pak").read_bytes(), b"BG3_PAK_FLAT")
                self.assertEqual((bg3_mods_root / "CarryWeight.pak").read_bytes(), b"BG3_PAK_WRAPPED")
                self.assertFalse((bg3_mods_root / "BetterUI-2.0").exists())
                self.assertFalse((bg3_mods_root / "CarryWeight").exists())
                self.assertFalse(any("__MACOSX" in str(p) or ".DS_Store" in p.name for p in bg3_mods_root.rglob("*")))
                listed_bg3 = list_installed_mods(tx, str(bg3_dir), "bg3")
                self.assertEqual({m["name"] for m in listed_bg3["mods"]}, {"BetterUI.pak", "CarryWeight.pak"})

                install_mod_via_transport(
                    tx, cp_prefixed_zip, game_id="1091500", game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir), adapter="cyberpunk", dry_run=False,
                )
                install_mod_via_transport(
                    tx, cp_flat_zip, game_id="1091500", game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir), adapter="cyberpunk", dry_run=False,
                )
                cp_mod_dir = cp_dir / "archive" / "pc" / "mod"
                self.assertEqual((cp_mod_dir / "PanamOutfit.archive").read_bytes(), b"CP_ARCHIVE_1")
                self.assertEqual((cp_mod_dir / "PanamOutfit.archive.xl").read_bytes(), b"CP_XL_1")
                self.assertEqual((cp_mod_dir / "NovaLUT.archive").read_bytes(), b"CP_FLAT_ARCHIVE")
                self.assertEqual((cp_mod_dir / "NovaLUT.archive.xl").read_bytes(), b"CP_FLAT_XL")
                self.assertFalse((cp_mod_dir / "PanamOutfit-1.0").exists())
                self.assertFalse((cp_mod_dir / "archive").exists())

                install_mod_via_transport(
                    tx, bep_zip, game_id="632360", game_name="Risk of Rain 2",
                    install_dir=str(ror_dir), adapter="bepinex", dry_run=False,
                )
                self.assertEqual(
                    (ror_dir / "BepInEx" / "plugins" / "RiskMod" / "RiskMod.dll").read_bytes(),
                    b"BEPINEX_DLL",
                )
                self.assertFalse((ror_dir / "BepInEx" / "plugins" / "RiskMod-1.2").exists())

        # 2. EmuDeck junction/symlink deduplication (<Drive>:\Emulation + %USERPROFILE%\Emulation symlink)
        with tempfile.TemporaryDirectory() as tmp_emu:
            eroot = Path(tmp_emu)
            real_emu = eroot / "SD_Emulation"
            (real_emu / "roms" / "snes").mkdir(parents=True)
            (real_emu / "roms" / "snes" / "EarthBound.sfc").write_bytes(b"ROM_BYTES")
            (real_emu / "saves" / "retroarch").mkdir(parents=True)
            (real_emu / "saves" / "retroarch" / "EarthBound.srm").write_bytes(b"SAVE_BYTES")

            user_prof = eroot / "User"
            user_prof.mkdir(parents=True)
            link_emu = user_prof / "Emulation"
            os.symlink(real_emu, link_emu, target_is_directory=True)

            dup_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[str(real_emu), str(link_emu)],
                volumes=[{"letter": "D", "root": "D:\\", "fs": "NTFS", "free_bytes": 60 * 1024**3, "total_bytes": 256 * 1024**3}],
                backup_root=str(eroot / "AllyCompanion"),
                user_profile=str(user_prof),
            )
            emu_tx = _TempHandheldTransport(extra_env={"USERPROFILE": str(user_prof)})
            with mock.patch("ally_companion.features.emudeck.discover_environment", return_value=dup_env):
                audit_out = audit_emudeck(emu_tx)
                self.assertEqual(audit_out["total_roms"], 1)
                self.assertEqual(len(audit_out["save_dirs"]), 1)

                bak_out = backup_emudeck_saves(emu_tx, dry_run=False)
                self.assertTrue(bak_out["ok"])
                self.assertEqual(bak_out["files"], 1)
                with zipfile.ZipFile(bak_out["zip_path"], "r") as zf:
                    payload_entries = [n for n in zf.namelist() if n != "_ally_snapshot_manifest.json"]
                    self.assertEqual(payload_entries, ["emudeck_0/retroarch/EarthBound.srm"])

        # 3. Full backup-and-restore roundtrip for UWP B9ECED6F.ArmouryCrateSE_*\LocalState\{ConsoleGameProfile,GamePadCustomize}
        with tempfile.TemporaryDirectory() as tmp_uwp:
            uroot = Path(tmp_uwp)
            user_prof = uroot / "User"
            uwp_ls = (
                user_prof
                / "AppData"
                / "Local"
                / "Packages"
                / "B9ECED6F.ArmouryCrateSE_qmba6cd70vzyy"
                / "LocalState"
            )
            cgp = uwp_ls / "ConsoleGameProfile"
            gpc = uwp_ls / "GamePadCustomize"
            cgp.mkdir(parents=True)
            gpc.mkdir(parents=True)
            cgp_bytes = b'{"game":"Cyberpunk2077","gyro":true}'
            gpc_bytes = b'{"deadzone":{"left":0.05,"right":0.05}}'
            (cgp / "cp2077_mapping.json").write_bytes(cgp_bytes)
            (gpc / "ally_x_sticks.json").write_bytes(gpc_bytes)

            uwp_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 60 * 1024**3, "total_bytes": 512 * 1024**3}],
                backup_root=str(uroot / "AllyCompanion"),
                user_profile=str(user_prof),
            )
            uwp_tx = _TempHandheldTransport(
                extra_env={
                    "USERPROFILE": str(user_prof),
                    "LOCALAPPDATA": str(user_prof / "AppData" / "Local"),
                }
            )
            with mock.patch("ally_companion.features.controller.discover_environment", return_value=uwp_env):
                uwp_bak = backup_controller_profiles(uwp_tx, dry_run=False)
                self.assertTrue(uwp_bak["ok"])
                self.assertEqual(uwp_bak["total_files"], 2)

                (cgp / "cp2077_mapping.json").write_bytes(b'{"corrupted":true}')
                (gpc / "ally_x_sticks.json").unlink()

                uwp_rest = restore_controller_profiles(uwp_tx, archive_name=uwp_bak["archive_name"], dry_run=False)
                self.assertTrue(uwp_rest["ok"])
                self.assertEqual(uwp_rest["restored_count"], 2)
                self.assertEqual((cgp / "cp2077_mapping.json").read_bytes(), cgp_bytes)
                self.assertEqual((gpc / "ally_x_sticks.json").read_bytes(), gpc_bytes)

    def test_windows_ntfs_junction_mod_removal_preserves_external_hardlinks_and_3level_remote_anticheat(self) -> None:
        from ally_companion.features.mods.engines import remove_or_toggle_mod
        from ally_companion.features.snapshot import collect_overview_snapshot

        # 1. Local & transport mod removal with simulated Windows NTFS junction (islink == False, st_file_attributes & 0x400 != 0)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vortex_staging = root / "VortexExternalStaging" / "CoolJunctionMod"
            vortex_staging.mkdir(parents=True)
            ext_asset = vortex_staging / "asset.bin"
            ext_hardlink_peer = root / "VortexArchivePeer.bin"
            ext_payload = b"EXTERNAL_VORTEX_ASSET_MUST_SURVIVE"
            ext_asset.write_bytes(ext_payload)
            os.link(ext_asset, ext_hardlink_peer)
            self.assertEqual(os.stat(ext_asset).st_nlink, 2)

            game_dir = root / "Steam" / "steamapps" / "common" / "Stardew Valley"
            mods_dir = game_dir / "Mods"
            mods_dir.mkdir(parents=True)
            backup_root = root / "AllyCompanion"

            # Create symlink on POSIX, then wrap os.path.islink/Path.is_symlink to return False while os.lstat sets st_file_attributes = 0x410
            junction_mod = mods_dir / "CoolJunctionMod"
            os.symlink(vortex_staging, junction_mod, target_is_directory=True)

            orig_lstat = os.lstat

            class _FakeJunctionStat:
                def __init__(self, st: os.stat_result) -> None:
                    self._st = st
                    self.st_file_attributes = 0x410

                def __getattr__(self, item: str) -> Any:
                    return getattr(self._st, item)

            def _junction_lstat(p: Any, *args: Any, **kwargs: Any) -> Any:
                st = orig_lstat(p, *args, **kwargs)
                if os.path.abspath(os.fspath(p)) == str(junction_mod):
                    return _FakeJunctionStat(st)
                return st

            with (
                mock.patch("os.path.islink", return_value=False),
                mock.patch.object(Path, "is_symlink", return_value=False),
                mock.patch("os.lstat", side_effect=_junction_lstat),
            ):
                loc_rm = remove_or_toggle_mod(
                    target_mod_dir=mods_dir,
                    mod_name="CoolJunctionMod",
                    action="remove",
                    backup_root=backup_root / "LocalModBackups",
                )
            self.assertTrue(loc_rm["ok"])
            self.assertEqual(loc_rm["hardlinks_broken"], 0)
            self.assertFalse(junction_mod.exists())
            self.assertEqual(ext_asset.read_bytes(), ext_payload)
            self.assertEqual(os.stat(ext_asset).st_nlink, 2)

            # Transport path: test both a top-level junctioned mod AND a mod containing a child NTFS junction
            os.symlink(vortex_staging, junction_mod, target_is_directory=True)
            parent_mod = mods_dir / "ParentWithChildJunction"
            parent_mod.mkdir(parents=True)
            (parent_mod / "manifest.json").write_text('{"Name":"Parent","UniqueID":"Me.Parent","Version":"1.2.0"}', encoding="utf-8")
            child_junc = parent_mod / "LinkedSubfolder"
            os.symlink(vortex_staging, child_junc, target_is_directory=True)

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(root / "Steam"),
                steam_libraries=[str(root / "Steam")],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 50 * 1024**3, "total_bytes": 256 * 1024**3}],
                backup_root=str(backup_root),
                user_profile=str(root / "User"),
            )
            tx = _TempHandheldTransport()
            orig_tx_py = tx.run_python

            def _sim_ntfs_junction_py(script: str, timeout: int = 30) -> CommandResult:
                shim = (
                    "import os as _os\n"
                    f"_jpaths = {{{json.dumps(str(junction_mod))}, {json.dumps(str(child_junc))}}}\n"
                    "_orig_lstat = _os.lstat\n"
                    "class _JStat:\n"
                    "    def __init__(self, st):\n"
                    "        self._st = st\n"
                    "        self.st_file_attributes = 0x410\n"
                    "    def __getattr__(self, k):\n"
                    "        return getattr(self._st, k)\n"
                    "def _patched_lstat(p, *a, **kw):\n"
                    "    st = _orig_lstat(p, *a, **kw)\n"
                    "    if _os.path.abspath(_os.fspath(p)) in _jpaths:\n"
                    "        return _JStat(st)\n"
                    "    return st\n"
                    "_os.path.islink = lambda _p: False\n"
                    "_os.lstat = _patched_lstat\n"
                )
                return orig_tx_py(shim + script, timeout=timeout)

            with (
                mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=fake_env),
                mock.patch.object(tx, "run_python", side_effect=_sim_ntfs_junction_py),
            ):
                rm1 = toggle_or_remove_mod_via_transport(
                    tx,
                    game_name="Stardew Valley",
                    install_dir=str(game_dir),
                    adapter="smapi",
                    mod_name="CoolJunctionMod",
                    action="remove",
                    dry_run=False,
                )
                rm2 = toggle_or_remove_mod_via_transport(
                    tx,
                    game_name="Stardew Valley",
                    install_dir=str(game_dir),
                    adapter="smapi",
                    mod_name="ParentWithChildJunction",
                    action="remove",
                    dry_run=False,
                )

            self.assertTrue(rm1["ok"])
            self.assertEqual(rm1["hardlinks_broken"], 0)
            self.assertTrue(rm2["ok"])
            self.assertEqual(rm2["hardlinks_broken"], 0)
            self.assertFalse(junction_mod.exists())
            self.assertFalse(parent_mod.exists())
            self.assertEqual(ext_asset.read_bytes(), ext_payload)
            self.assertEqual(os.stat(ext_asset).st_nlink, 2)

        # 2. 3-level Unreal Engine <InstallDir>/Binaries/Win64/EasyAntiCheat_EOS.exe over remote_ssh
        with tempfile.TemporaryDirectory() as tmp_ac:
            r_ac = Path(tmp_ac)
            remote_steam = r_ac / "RemoteDiskC" / "Steam"
            ue_game = remote_steam / "steamapps" / "common" / "CustomUE5Shooter"
            (ue_game / "Binaries" / "Win64").mkdir(parents=True)
            (ue_game / "Binaries" / "Win64" / "EasyAntiCheat_EOS.exe").write_bytes(b"EAC_UE5")
            (remote_steam / "steamapps" / "appmanifest_919191.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"919191"\n\t"name"\t\t"Custom UE5 Shooter"\n'
                '\t"installdir"\t\t"CustomUE5Shooter"\n\t"SizeOnDisk"\t\t"4096"\n}\n',
                encoding="utf-8",
            )

            ac_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(remote_steam),
                steam_libraries=[str(remote_steam)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 50 * 1024**3, "total_bytes": 256 * 1024**3}],
                backup_root=str(r_ac / "AllyCompanion"),
                user_profile=str(r_ac / "User"),
            )
            ac_tx = _TempHandheldTransport()
            ac_tx.mode_name = "remote_ssh"  # type: ignore[attr-defined]

            orig_ac_py = ac_tx.run_python

            def _remote_only_win_install_dir_py(script: str, timeout: int = 30) -> CommandResult:
                res = orig_ac_py(script, timeout=timeout)
                stripped = res.stdout.strip()
                if res.ok and stripped.startswith("["):
                    parsed = json.loads(stripped)
                    if isinstance(parsed, list):
                        for g in parsed:
                            if isinstance(g, dict) and g.get("id") == "919191":
                                g["install_dir"] = r"C:\Steam\steamapps\common\CustomUE5Shooter"
                        return CommandResult(res.returncode, json.dumps(parsed), res.stderr)
                return res

            with (
                mock.patch("ally_companion.features.storage.discover_environment", return_value=ac_env),
                mock.patch.object(ac_tx, "run_python", side_effect=_remote_only_win_install_dir_py),
            ):
                games_inv = list_installed_games(ac_tx)
                self.assertEqual(len(games_inv["games"]), 1)
                self.assertEqual(
                    games_inv["games"][0]["install_dir"],
                    r"C:\Steam\steamapps\common\CustomUE5Shooter",
                )
                self.assertTrue(games_inv["games"][0]["has_anticheat_binaries"])

                mod_disc = discover_moddable_games(ac_tx)
                self.assertEqual(mod_disc["active"], [])
                self.assertEqual(len(mod_disc["excluded"]), 1)
                self.assertTrue(mod_disc["excluded"][0]["anti_cheat_protected"])

            # Also verify collect_overview_snapshot 3rd-level scan marks CustomUE5Shooter excluded
            orig_snap_py = ac_tx.run_python

            def _snap_py(script: str, timeout: int = 30) -> CommandResult:
                patched = script.replace(
                    "for lib in steam_libs_list:",
                    f"for lib in [{json.dumps(str(remote_steam))}]:",
                )
                res = orig_snap_py(patched, timeout=timeout)
                if res.ok and res.stdout.strip().startswith("{"):
                    parsed = json.loads(res.stdout)
                    for g in parsed.get("games", []):
                        if isinstance(g, dict) and g.get("id") == "919191":
                            g["install_dir"] = r"C:\Steam\steamapps\common\CustomUE5Shooter"
                    return CommandResult(res.returncode, json.dumps(parsed), res.stderr)
                return res

            with mock.patch.object(ac_tx, "run_python", side_effect=_snap_py):
                snap = collect_overview_snapshot(ac_tx, mode_hint="remote_ssh")
                excluded_names = [g["name"] for g in snap.get("excluded", [])]
                active_names = [g["name"] for g in snap.get("games", [])]
                self.assertIn("Custom UE5 Shooter", excluded_names)
                self.assertNotIn("Custom UE5 Shooter", active_names)

    def test_round3_readonly_atomic_mods_multitree_lifecycle_remote_ac_fomod_dot_and_esde(self) -> None:
        import contextlib

        from ally_companion.config import CompanionConfig
        from ally_companion.features.controller import (
            backup_controller_profiles,
            restore_controller_profiles,
        )
        from ally_companion.features.emudeck import audit_emudeck
        from ally_companion.features.mods.archive import inspect_mod_archive, plan_fomod_install
        from ally_companion.features.mods.engines import (
            install_mod_archive,
            install_mod_via_transport,
            list_installed_mods,
            resolve_mod_folder,
            rollback_mod_backup_via_transport,
            toggle_or_remove_mod_via_transport,
        )
        from ally_companion.safety import assert_safe_archive_member

        # 1. Adversarial archive member checks: nested colons (NTFS ADS), illegal chars (*?"<>|), trailing dot/space
        with tempfile.TemporaryDirectory() as tmp_adv:
            adv_root = Path(tmp_adv)
            for bad_member in (
                "AdsMod/plugin.dll:evil_stream",
                "AdsMod/readme.txt:$DATA",
                "BadMod/file*name.dll",
                "BadMod/what?.json",
                'BadMod/quote"here.txt',
                "BadMod/lt<gt>.bin",
                "BadMod/pipe|seg.cfg",
                "TrailSub/sub./data.txt",
                "TrailSub/sub /data.txt",
            ):
                with self.assertRaises(SafetyViolationError, msg=bad_member):
                    assert_safe_archive_member(bad_member)
                bad_zip = adv_root / "adv_bad.zip"
                with zipfile.ZipFile(bad_zip, "w") as zf:
                    zf.writestr(bad_member, b"BAD")
                with self.assertRaises(SafetyViolationError, msg=bad_member):
                    inspect_mod_archive(bad_zip)

            # FOMOD './' and '.\' relative source/destination directives
            fomod_xml = (
                '<config><moduleName>DotRel</moduleName><requiredInstallFiles>'
                '<folder source="00 Core" destination="./" />'
                '<folder source="01 Sub" destination=".\\configs" />'
                '<file source="./02 Extra/plugin.dll" destination="./plugins/" />'
                "</requiredInstallFiles></config>"
            )
            fomod_members = [
                "00 Core/main.lua",
                "01 Sub/settings.ini",
                "02 Extra/plugin.dll",
                "fomod/ModuleConfig.xml",
            ]
            planned = plan_fomod_install(fomod_xml, fomod_members)
            dests_by_src = {src: dst for src, dst in planned}
            self.assertEqual(dests_by_src["00 Core/main.lua"], "main.lua")
            self.assertEqual(dests_by_src["01 Sub/settings.ini"], "configs/settings.ini")
            self.assertEqual(dests_by_src["02 Extra/plugin.dll"], "plugins/plugin.dll")

        # 2. Read-only (0o444) non-hardlinked destination overwrite + mid-swap failure rollback + controller restore
        with tempfile.TemporaryDirectory() as tmp_ro:
            ro_root = Path(tmp_ro)
            bkp_root = ro_root / "AllyCompanion"
            game_dir = ro_root / "Games" / "IndieRPG"
            mod_folder = game_dir / "Mods" / "PackMod"
            mod_folder.mkdir(parents=True)
            f_first = mod_folder / "a_first.json"
            f_ro = mod_folder / "b_readonly.dll"
            f_first.write_bytes(b"v1_first")
            f_ro.write_bytes(b"v1_readonly")
            os.chmod(f_ro, 0o444)

            v2_zip = ro_root / "PackMod.zip"
            with zipfile.ZipFile(v2_zip, "w") as zf:
                zf.writestr("PackMod/a_first.json", b"v2_first")
                zf.writestr("PackMod/b_readonly.dll", b"v2_readonly")

            ro_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "D", "root": "D:\\", "fs": "NTFS", "free_bytes": 40 * 1024**3, "total_bytes": 128 * 1024**3}],
                backup_root=str(bkp_root),
                user_profile=str(ro_root / "User"),
            )
            ro_tx = _TempHandheldTransport()

            try:
                with mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=ro_env):
                    # dry_run=True reports will_overwrite=True when files exist on disk
                    prev_ro = install_mod_via_transport(
                        ro_tx,
                        v2_zip,
                        game_name="Indie RPG",
                        install_dir=str(game_dir),
                        adapter="generic",
                        dry_run=True,
                    )
                    self.assertTrue(prev_ro["will_overwrite"])
                    self.assertEqual(prev_ro["overwrite_count"], 2)

                    # Inject failure on 2nd os.replace inside py_apply -> a_first.json MUST roll back to v1_first!
                    orig_run_py = ro_tx.run_python

                    def _inject_second_replace_fail(script: str, timeout: int = 30) -> CommandResult:
                        if "ally_mod." in script:
                            hook = (
                                "import os as _os_h\n"
                                "_orig_rep = _os_h.replace\n"
                                "_rep_cnt = [0]\n"
                                "def _fail_rep(s, d):\n"
                                "    if '.ally_mod.' in str(s):\n"
                                "        _rep_cnt[0] += 1\n"
                                "        if _rep_cnt[0] == 2:\n"
                                "            raise PermissionError('Simulated mid-swap lock failure')\n"
                                "    return _orig_rep(s, d)\n"
                                "_os_h.replace = _fail_rep\n"
                            )
                            return orig_run_py(hook + script, timeout=timeout)
                        return orig_run_py(script, timeout=timeout)

                    with (
                        mock.patch.object(ro_tx, "run_python", side_effect=_inject_second_replace_fail),
                        self.assertRaisesRegex(SafetyViolationError, "Simulated mid-swap lock failure"),
                    ):
                        install_mod_via_transport(
                            ro_tx,
                            v2_zip,
                            game_name="Indie RPG",
                            install_dir=str(game_dir),
                            adapter="generic",
                            dry_run=False,
                        )
                    self.assertEqual(f_first.read_bytes(), b"v1_first")
                    self.assertEqual(f_ro.read_bytes(), b"v1_readonly")

                    # Real overwrite succeeds cleanly over 0o444 b_readonly.dll
                    upd_res = install_mod_via_transport(
                        ro_tx,
                        v2_zip,
                        game_name="Indie RPG",
                        install_dir=str(game_dir),
                        adapter="generic",
                        dry_run=False,
                    )
                    self.assertTrue(upd_res["ok"])
                    self.assertTrue(bool(upd_res["backup_id"]))
                    self.assertEqual(f_first.read_bytes(), b"v2_first")
                    self.assertEqual(f_ro.read_bytes(), b"v2_readonly")

                    # Lock destination 0o444 again, then rollback_mod_backup_via_transport MUST restore v1 cleanly
                    os.chmod(f_ro, 0o444)
                    rb_ro = rollback_mod_backup_via_transport(
                        ro_tx,
                        backup_id=upd_res["backup_id"],
                        dry_run=False,
                    )
                    self.assertTrue(rb_ro["ok"])
                    self.assertEqual(f_first.read_bytes(), b"v1_first")
                    self.assertEqual(f_ro.read_bytes(), b"v1_readonly")

                # Local install_mod_archive over 0o444 target must also succeed cleanly
                loc_target = ro_root / "LocalMods"
                loc_pack = loc_target / "PackMod"
                loc_pack.mkdir(parents=True)
                (loc_pack / "a_first.json").write_bytes(b"loc_v1_a")
                loc_ro_dll = loc_pack / "b_readonly.dll"
                loc_ro_dll.write_bytes(b"loc_v1_ro")
                os.chmod(loc_ro_dll, 0o444)
                loc_res = install_mod_archive(
                    v2_zip,
                    game_name="Indie RPG",
                    target_mod_dir=loc_target,
                    backup_root=ro_root / "LocalBackups",
                    dry_run=False,
                )
                self.assertTrue(loc_res["ok"])
                self.assertEqual(loc_ro_dll.read_bytes(), b"v2_readonly")

                # Controller profile restore over 0o444 destination file
                acse_dir = ro_root / "User" / "AppData" / "Local" / "Packages" / "B9ECED6F.ArmouryCrateSE_qmba6cd70vzyy" / "LocalState" / "GamePadCustomize"
                acse_dir.mkdir(parents=True)
                prof_xml = acse_dir / "GamepadProfile.xml"
                prof_xml.write_bytes(b"<profile>ORIGINAL_CTRL_V1</profile>")
                with mock.patch("ally_companion.features.controller.discover_environment", return_value=ro_env):
                    bkp_ctrl = backup_controller_profiles(
                        ro_tx,
                        dry_run=False,
                        extra_profile_dirs=[str(acse_dir)],
                    )
                    self.assertTrue(bkp_ctrl["ok"])
                    self.assertTrue(bkp_ctrl["archive_name"])
                    prof_xml.write_bytes(b"<profile>MUTATED_LOCKED_CTRL</profile>")
                    os.chmod(prof_xml, 0o444)
                    rest_ctrl = restore_controller_profiles(
                        ro_tx,
                        archive_name=bkp_ctrl["archive_name"],
                        dry_run=False,
                    )
                    self.assertTrue(rest_ctrl["ok"])
                    self.assertEqual(prof_xml.read_bytes(), b"<profile>ORIGINAL_CTRL_V1</profile>")
            finally:
                for p in ro_root.rglob("*"):
                    if p.is_file() and not p.is_symlink():
                        with contextlib.suppress(OSError):
                            os.chmod(p, 0o644)

        # 3. Full lifecycle for route_to_install_dir=True multi-tree Cyberpunk (pure + hybrid) and BepInEx mods
        with tempfile.TemporaryDirectory() as tmp_mt:
            mt_root = Path(tmp_mt)
            mt_bkp = mt_root / "AllyCompanion"
            cp_dir = mt_root / "Games" / "Cyberpunk 2077"
            cp_dir.mkdir(parents=True)
            bep_dir = mt_root / "Games" / "Risk of Rain 2"
            bep_dir.mkdir(parents=True)

            mt_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "D", "root": "D:\\", "fs": "NTFS", "free_bytes": 40 * 1024**3, "total_bytes": 128 * 1024**3}],
                backup_root=str(mt_bkp),
                user_profile=str(mt_root / "User"),
            )
            mt_tx = _TempHandheldTransport()

            pure_cp_zip = mt_root / "CyberScriptMod.zip"
            with zipfile.ZipFile(pure_cp_zip, "w") as zf:
                zf.writestr("r6/scripts/CyberScriptMod/main.reds", b"public func Hello() {}")
                zf.writestr("red4ext/plugins/CyberScriptMod/CyberScriptMod.dll", b"RED4EXT_DLL")

            hybrid_cp_zip = mt_root / "HybridMod.zip"
            with zipfile.ZipFile(hybrid_cp_zip, "w") as zf:
                zf.writestr("r6/scripts/HybridMod/main.reds", b"public func Hybrid() {}")
                zf.writestr("archive/pc/mod/HybridMod.archive", b"ARCHIVE_XL_PAYLOAD")

            bep_patch_zip = mt_root / "BepPatchPack.zip"
            with zipfile.ZipFile(bep_patch_zip, "w") as zf:
                zf.writestr("BepInEx/patchers/BepPatchPack/patcher.dll", b"PATCHER_DLL")
                zf.writestr("BepInEx/config/BepPatchPack.cfg", b"[General]\nEnabled = true\n")

            with mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=mt_env):
                # (a) Pure Cyberpunk script+RED4ext mod: install -> list -> disable -> enable -> remove -> rollback remove -> rollback install
                cp_inst = install_mod_via_transport(
                    mt_tx,
                    pure_cp_zip,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    dry_run=False,
                )
                self.assertTrue(cp_inst["ok"])
                self.assertTrue(bool(cp_inst["backup_id"]))
                reds_fp = cp_dir / "r6" / "scripts" / "CyberScriptMod" / "main.reds"
                dll_fp = cp_dir / "red4ext" / "plugins" / "CyberScriptMod" / "CyberScriptMod.dll"
                self.assertTrue(reds_fp.is_file())
                self.assertTrue(dll_fp.is_file())

                cp_listed = list_installed_mods(mt_tx, str(cp_dir), adapter="cyberpunk")
                self.assertEqual([m["name"] for m in cp_listed["mods"]], ["CyberScriptMod"])
                self.assertTrue(cp_listed["mods"][0]["enabled"])

                toggle_or_remove_mod_via_transport(
                    mt_tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="CyberScriptMod",
                    action="disable",
                )
                self.assertFalse(reds_fp.exists())
                self.assertFalse(dll_fp.exists())
                cp_dis = list_installed_mods(mt_tx, str(cp_dir), adapter="cyberpunk")
                self.assertFalse(cp_dis["mods"][0]["enabled"])

                toggle_or_remove_mod_via_transport(
                    mt_tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="CyberScriptMod",
                    action="enable",
                )
                self.assertTrue(reds_fp.is_file())
                self.assertTrue(dll_fp.is_file())

                cp_rem = toggle_or_remove_mod_via_transport(
                    mt_tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="CyberScriptMod",
                    action="remove",
                )
                self.assertFalse(reds_fp.exists())
                self.assertFalse(dll_fp.exists())
                self.assertEqual(list_installed_mods(mt_tx, str(cp_dir), adapter="cyberpunk")["mods"], [])

                # 1-click rollback of remove restores all files + list visibility
                rollback_mod_backup_via_transport(mt_tx, backup_id=cp_rem["backup_id"], dry_run=False)
                self.assertTrue(reds_fp.is_file())
                self.assertTrue(dll_fp.is_file())
                self.assertEqual(
                    [m["name"] for m in list_installed_mods(mt_tx, str(cp_dir), adapter="cyberpunk")["mods"]],
                    ["CyberScriptMod"],
                )

                # 1-click rollback of initial fresh install removes newly created root-routed files cleanly
                rollback_mod_backup_via_transport(mt_tx, backup_id=cp_inst["backup_id"], dry_run=False)
                self.assertFalse(reds_fp.exists())
                self.assertFalse(dll_fp.exists())
                self.assertEqual(list_installed_mods(mt_tx, str(cp_dir), adapter="cyberpunk")["mods"], [])

                # (b) Hybrid Cyberpunk mod (r6/scripts + archive/pc/mod/*.archive): zero duplicates & zero orphans on remove
                install_mod_via_transport(
                    mt_tx,
                    hybrid_cp_zip,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    dry_run=False,
                )
                hyb_listed = list_installed_mods(mt_tx, str(cp_dir), adapter="cyberpunk")
                self.assertEqual([m["name"] for m in hyb_listed["mods"]], ["HybridMod"])
                toggle_or_remove_mod_via_transport(
                    mt_tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="HybridMod.archive",
                    action="remove",
                )
                self.assertFalse((cp_dir / "archive" / "pc" / "mod" / "HybridMod.archive").exists())
                self.assertFalse((cp_dir / "r6" / "scripts" / "HybridMod" / "main.reds").exists())

                # (c) BepInEx patchers + config multi-tree lifecycle
                bep_inst = install_mod_via_transport(
                    mt_tx,
                    bep_patch_zip,
                    game_name="Risk of Rain 2",
                    install_dir=str(bep_dir),
                    adapter="bepinex",
                    dry_run=False,
                )
                self.assertTrue(bep_inst["ok"])
                bep_dll = bep_dir / "BepInEx" / "patchers" / "BepPatchPack" / "patcher.dll"
                bep_cfg = bep_dir / "BepInEx" / "config" / "BepPatchPack.cfg"
                self.assertTrue(bep_dll.is_file())
                self.assertTrue(bep_cfg.is_file())
                self.assertEqual(
                    [m["name"] for m in list_installed_mods(mt_tx, str(bep_dir), adapter="bepinex")["mods"]],
                    ["BepPatchPack"],
                )
                toggle_or_remove_mod_via_transport(
                    mt_tx,
                    game_name="Risk of Rain 2",
                    install_dir=str(bep_dir),
                    adapter="bepinex",
                    mod_name="BepPatchPack",
                    action="disable",
                )
                self.assertFalse(bep_dll.exists())
                self.assertFalse(bep_cfg.exists())
                toggle_or_remove_mod_via_transport(
                    mt_tx,
                    game_name="Risk of Rain 2",
                    install_dir=str(bep_dir),
                    adapter="bepinex",
                    mod_name="BepPatchPack",
                    action="enable",
                )
                self.assertTrue(bep_dll.is_file())
                bep_rem = toggle_or_remove_mod_via_transport(
                    mt_tx,
                    game_name="Risk of Rain 2",
                    install_dir=str(bep_dir),
                    adapter="bepinex",
                    mod_name="BepPatchPack",
                    action="remove",
                )
                self.assertFalse(bep_dll.exists())
                self.assertFalse(bep_cfg.exists())
                rollback_mod_backup_via_transport(mt_tx, backup_id=bep_rem["backup_id"], dry_run=False)
                self.assertTrue(bep_dll.is_file())
                self.assertTrue(bep_cfg.is_file())

        # 4. Remote-SSH custom mod target anti-cheat binary lock + uppercase adapter normalization + upsert_device(activate=False)
        cfg_legacy = CompanionConfig(mode="remote_ssh", host="192.168.1.10", ssh_user="PrimaryUser")
        cfg_legacy.upsert_device(
            device_id="ally-second",
            name="Secondary Ally",
            host="192.168.1.20",
            ssh_user="SecondUser",
            activate=False,
        )
        self.assertEqual(cfg_legacy.host, "192.168.1.10")
        self.assertEqual(cfg_legacy.ssh_user, "PrimaryUser")
        self.assertEqual(len(cfg_legacy.get_devices()), 2)

        ct_bg3 = cfg_legacy.add_custom_mod_target("Custom BG3", r"D:\Games\BG3", adapter="BG3")
        self.assertEqual(ct_bg3["adapter"], "bg3")
        self.assertIn(
            "Larian Studios",
            resolve_mod_folder(r"D:\Games\BG3", "BG3", localappdata=r"C:\Users\Player\AppData\Local"),
        )
        self.assertIn(
            "Balatro",
            resolve_mod_folder(r"D:\Games\Balatro", "Balatro", appdata=r"C:\Users\Player\AppData\Roaming"),
        )
        self.assertIn(
            "archive",
            resolve_mod_folder(r"D:\Games\CP2077", "Cyberpunk"),
        )

        with tempfile.TemporaryDirectory() as tmp_ct:
            ct_root = Path(tmp_ct)
            remote_secret = ct_root / "RemoteCustomArena"
            (remote_secret / "BattlEye").mkdir(parents=True)
            (remote_secret / "BattlEye" / "BEService_x64.exe").write_bytes(b"BE_SVC")
            fake_win_custom_dir = r"D:\CustomTargets\SecretArena"
            self.assertFalse(os.path.isdir(fake_win_custom_dir))

            ct_tx = _TempHandheldTransport()
            ct_tx.mode_name = "remote_ssh"  # type: ignore[attr-defined]
            orig_ct_py = ct_tx.run_python

            def _translate_custom_win_py(script: str, timeout: int = 30) -> CommandResult:
                patched = script.replace(
                    json.dumps(fake_win_custom_dir),
                    json.dumps(str(remote_secret)),
                )
                res = orig_ct_py(patched, timeout=timeout)
                out_txt = res.stdout.replace(
                    json.dumps(str(remote_secret)),
                    json.dumps(fake_win_custom_dir),
                )
                return CommandResult(res.returncode, out_txt, res.stderr)

            with mock.patch.object(ct_tx, "run_python", side_effect=_translate_custom_win_py):
                disc_ct = discover_moddable_games(
                    ct_tx,
                    installed_games=[],
                    custom_targets=[
                        {
                            "id": "custom:secret-arena",
                            "name": "Secret Arena",
                            "install_dir": fake_win_custom_dir,
                            "adapter": "Generic",
                        }
                    ],
                )
                self.assertEqual(disc_ct["active"], [])
                self.assertEqual(len(disc_ct["excluded"]), 1)
                self.assertTrue(disc_ct["excluded"][0]["anti_cheat_protected"])
                self.assertEqual(disc_ct["excluded"][0]["adapter"], "generic")

                with self.assertRaisesRegex(SafetyViolationError, "Anti-cheat"):
                    list_installed_mods(ct_tx, fake_win_custom_dir, adapter="Generic")

        # 5. ES-DE multi-root gamelist.xml (<alternativeEmulator> + <gameList>) must pass audit_emudeck
        with tempfile.TemporaryDirectory() as tmp_emu:
            emu_root = Path(tmp_emu) / "Emulation"
            sw_roms = emu_root / "roms" / "switch"
            sw_roms.mkdir(parents=True)
            (sw_roms / "GameTitle.nsp").write_bytes(b"ROM")
            (sw_roms / "gamelist.xml").write_text(
                '<?xml version="1.0"?>\n'
                "<alternativeEmulator>\n"
                "    <label>Eden (Standalone)</label>\n"
                "</alternativeEmulator>\n"
                "<gameList>\n"
                "    <game>\n"
                "        <path>./GameTitle.nsp</path>\n"
                "        <name>Game Title</name>\n"
                "    </game>\n"
                "</gameList>\n",
                encoding="utf-8",
            )
            emu_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[str(emu_root)],
                volumes=[],
                backup_root=str(Path(tmp_emu) / "AllyCompanion"),
                user_profile=str(Path(tmp_emu) / "User"),
            )
            emu_tx = _TempHandheldTransport()
            with mock.patch("ally_companion.features.emudeck.discover_environment", return_value=emu_env):
                emu_report = audit_emudeck(emu_tx)
            self.assertTrue(emu_report["ok"])
            self.assertEqual(emu_report["valid_gamelists"], 1)
            self.assertEqual(emu_report["invalid_gamelists"], [])
            self.assertEqual(emu_report["warnings"], [])

    def test_round4_driveless_slash_blocks_adapter_aliases_multifile_bg3_cp_profiles_bool_ports_and_esde_symlinks(self) -> None:
        import hashlib

        from ally_companion.config import load_config, save_config
        from ally_companion.features.controller import (
            inspect_controller_profiles,
            restore_controller_profiles,
        )
        from ally_companion.features.mods.engines import (
            apply_mod_profile,
            check_game_update_mod_guard,
            install_mod_archive,
            save_mod_profile,
        )
        from ally_companion.features.wake import send_wake_on_lan

        # 1. Drive-less forward-slash Windows system/OEM paths blocked across mod install/rollback and controller inspect/restore
        bad_slash_dirs = (
            "/Windows/System32",
            "/Program Files/ASUS/Armoury Crate SE",
            "/ProgramData/ssh",
        )
        with tempfile.TemporaryDirectory() as tmp_sl:
            sl_root = Path(tmp_sl)
            sample_zip = sl_root / "SimpleMod.zip"
            with zipfile.ZipFile(sample_zip, "w") as zf:
                zf.writestr("SimpleMod/mod.txt", "hello")
            sl_tx = _TempHandheldTransport()
            sl_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[],
                backup_root=str(sl_root / "AllyCompanion"),
                user_profile=str(sl_root / "User"),
            )

            for bad_d in bad_slash_dirs:
                with self.assertRaises(SafetyViolationError, msg=f"install_mod_via_transport allowed {bad_d}"):
                    install_mod_via_transport(
                        sl_tx,
                        sample_zip,
                        game_name="Indie Game",
                        install_dir=bad_d,
                        adapter="generic",
                        dry_run=True,
                    )
                with self.assertRaises(SafetyViolationError, msg=f"install_mod_archive allowed {bad_d}"):
                    install_mod_archive(
                        sample_zip,
                        game_name="Indie Game",
                        target_mod_dir=Path(bad_d),
                        backup_root=sl_root / "LocalBkp",
                        dry_run=True,
                    )
                with (
                    mock.patch("ally_companion.features.controller.discover_environment", return_value=sl_env),
                    self.assertRaises(SafetyViolationError, msg=f"inspect_controller_profiles allowed {bad_d}"),
                ):
                    inspect_controller_profiles(sl_tx, extra_profile_dirs=[bad_d])

            # Tampered mod rollback manifest targeting '/Program Files/ASUS/Armoury Crate SE/x.dll' and simulated os.name == 'nt'
            bkp_entry = sl_root / "AllyCompanion" / "ModBackups" / "20261222_bad_rb"
            (bkp_entry / "files").mkdir(parents=True)
            payload_b = b"ROLLBACK_BYTES"
            (bkp_entry / "files" / "0_x.dll").write_bytes(payload_b)
            payload_sha = hashlib.sha256(payload_b).hexdigest()
            for bad_dest in ("/Program Files/ASUS/Armoury Crate SE/x.dll", "/Windows/System32/x.dll", "/ProgramData/ssh/x.dll"):
                (bkp_entry / "manifest.json").write_text(
                    json.dumps(
                        {
                            "backup_id": "20261222_bad_rb",
                            "action": "mod_overwrite",
                            "target": bad_dest.rsplit("/", 1)[0],
                            "entries": [
                                {
                                    "original_path": bad_dest,
                                    "backup_file": "0_x.dll",
                                    "sha256": payload_sha,
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                with (
                    mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=sl_env),
                    self.assertRaises(SafetyViolationError, msg=f"rollback_mod_backup allowed {bad_dest}"),
                ):
                    rollback_mod_backup_via_transport(sl_tx, backup_id="20261222_bad_rb", dry_run=True)

            # Simulated Windows os.name == 'nt' inside remote Python blocks even '/tmp/...' POSIX paths
            posix_target = re.sub(r"^[A-Za-z]:", "", (sl_root / "SafeOnPosix").as_posix())
            posix_dest = f"{posix_target}/x.dll"
            (bkp_entry / "manifest.json").write_text(
                json.dumps(
                    {
                        "backup_id": "20261222_bad_rb",
                        "action": "mod_overwrite",
                        "target": posix_target,
                        "entries": [{"original_path": posix_dest, "backup_file": "0_x.dll", "sha256": payload_sha}],
                    }
                ),
                encoding="utf-8",
            )

            class _SimWinNtTx(_TempHandheldTransport):
                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    return super().run_python("import os, shutil\nos.name = 'nt'\n" + script, timeout=timeout)

            with (
                mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=sl_env),
                self.assertRaisesRegex(SafetyViolationError, "Drive-less forward-slash"),
            ):
                rollback_mod_backup_via_transport(_SimWinNtTx(), backup_id="20261222_bad_rb", dry_run=True)

            # Controller restore blocks '/Windows/System32' & '/Program Files/ASUS/...' in both target_overrides and manifest source_path
            ctrl_dir = sl_root / "AllyCompanion" / "ControllerProfiles"
            ctrl_dir.mkdir(parents=True)
            ctrl_zip = ctrl_dir / "Profiles_20261222_010101.zip"
            xml_b = b"<ctrl>v1</ctrl>"
            with zipfile.ZipFile(ctrl_zip, "w") as zf:
                zf.writestr("0_Test/prof.xml", xml_b)
                zf.writestr(
                    "manifest.json",
                    json.dumps(
                        {
                            "archive_name": ctrl_zip.name,
                            "kind": "controller_profiles",
                            "total_files": 1,
                            "total_bytes": len(xml_b),
                            "sources": [
                                {
                                    "folder_key": "0_Test",
                                    "label": "TestProfiles",
                                    "source_path": "/Program Files/ASUS/Armoury Crate SE",
                                    "file_count": 1,
                                    "total_bytes": len(xml_b),
                                    "files": [
                                        {
                                            "arcname": "0_Test/prof.xml",
                                            "rel_path": "prof.xml",
                                            "bytes": len(xml_b),
                                            "sha256": hashlib.sha256(xml_b).hexdigest(),
                                        }
                                    ],
                                }
                            ],
                        }
                    ),
                )
            with mock.patch("ally_companion.features.controller.discover_environment", return_value=sl_env):
                with self.assertRaises(SafetyViolationError):
                    restore_controller_profiles(sl_tx, archive_name=ctrl_zip.name, dry_run=True)
                with self.assertRaises(SafetyViolationError):
                    restore_controller_profiles(
                        sl_tx,
                        archive_name=ctrl_zip.name,
                        target_overrides={"TestProfiles": "/Windows/System32"},
                        dry_run=True,
                    )
                # Under simulated os.name == 'nt', POSIX override path is rejected inside remote Python too
                driveless_override = re.sub(r"^[A-Za-z]:", "", (sl_root / "ValidOnPosixOnly").as_posix())
                with self.assertRaisesRegex(SafetyViolationError, "Drive-less forward-slash"):
                    restore_controller_profiles(
                        _SimWinNtTx(),
                        archive_name=ctrl_zip.name,
                        target_overrides={"TestProfiles": driveless_override},
                        dry_run=True,
                    )

        # 2. Adapter aliases ('lovely', 'steamodded', 'baldurs-gate-3', 'red4ext', 'everest', 'lumafly') across engines & catalog
        with tempfile.TemporaryDirectory() as tmp_al:
            al_root = Path(tmp_al)
            fake_appdata = al_root / "AppDataRoaming"
            fake_localapp = al_root / "AppDataLocal"
            bal_mods = fake_appdata / "Balatro" / "Mods"
            bg3_mods = fake_localapp / "Larian Studios" / "Baldur's Gate 3" / "Mods"
            bal_mods.mkdir(parents=True)
            bg3_mods.mkdir(parents=True)
            (bal_mods / "SteamoddedCore").mkdir()
            (bal_mods / "SteamoddedCore" / "core.lua").write_text("return {}", encoding="utf-8")
            (bg3_mods / "DiceSkin.pak").write_bytes(b"BG3_PAK")

            cp_game = al_root / "Steam" / "steamapps" / "common" / "Cyberpunk 2077"
            cp_game.mkdir(parents=True)
            (al_root / "Steam" / "steamapps" / "appmanifest_1091500.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"1091500"\n\t"name"\t\t"Cyberpunk 2077"\n'
                '\t"installdir"\t\t"Cyberpunk 2077"\n\t"buildid"\t\t"27201887"\n}\n',
                encoding="utf-8",
            )
            bal_game = al_root / "Steam" / "steamapps" / "common" / "Balatro"
            bal_game.mkdir(parents=True)
            (al_root / "Steam" / "steamapps" / "appmanifest_2379780.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"2379780"\n\t"name"\t\t"Balatro"\n'
                '\t"installdir"\t\t"Balatro"\n\t"buildid"\t\t"11111"\n}\n',
                encoding="utf-8",
            )

            class _EnvInjectTx(_TempHandheldTransport):
                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    env_prefix = (
                        "import os as _os\n"
                        f"_os.environ['APPDATA'] = {json.dumps(str(fake_appdata))}\n"
                        f"_os.environ['LOCALAPPDATA'] = {json.dumps(str(fake_localapp))}\n"
                    )
                    return super().run_python(env_prefix + script, timeout=timeout)

            al_tx = _EnvInjectTx()
            al_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(al_root / "Steam"),
                steam_libraries=[str(al_root / "Steam")],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[],
                backup_root=str(al_root / "AllyCompanion"),
                user_profile=str(al_root / "User"),
            )

            for bal_alias in ("lovely", "steamodded"):
                listed_bal = list_installed_mods(al_tx, str(bal_game), adapter=bal_alias)
                self.assertEqual([m["name"] for m in listed_bal["mods"]], ["SteamoddedCore"])

            listed_bg3 = list_installed_mods(al_tx, str(al_root / "BG3Install"), adapter="baldurs-gate-3")
            self.assertEqual([m["name"] for m in listed_bg3["mods"]], ["DiceSkin.pak"])

            # check_game_update_mod_guard with adapter='lovely' finds active mod inside %APPDATA%/Balatro/Mods
            with mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=al_env):
                guard_bal = check_game_update_mod_guard(al_tx, appid="2379780", install_dir=str(bal_game), adapter="lovely")
            self.assertEqual(guard_bal["active_mod_count"], 1)

            # install_mod_via_transport with adapter='red4ext' routes r6/ multi-tree archive to install_dir (not archive/pc/mod/r6)
            r6_zip = al_root / "RedScriptPack.zip"
            with zipfile.ZipFile(r6_zip, "w") as zf:
                zf.writestr("r6/scripts/RedScriptPack/init.reds", "// redscript")
            with mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=al_env):
                r6_inst = install_mod_via_transport(
                    al_tx,
                    r6_zip,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_game),
                    adapter="red4ext",
                    dry_run=False,
                )
            self.assertTrue(r6_inst["ok"])
            self.assertTrue((cp_game / "r6" / "scripts" / "RedScriptPack" / "init.reds").is_file())
            self.assertFalse((cp_game / "archive" / "pc" / "mod" / "r6").exists())

            # The newest loader for each tool, by the name people know it under.
            with (
                mock.patch(
                    "ally_companion.features.mods.sources.fetch_github_latest_release",
                    return_value={
                        "tag": "v0.7.1",
                        "assets": [{"name": "release.zip", "url": "https://github.com/example/rel/download/release.zip", "size": 100}],
                    },
                ),
                mock.patch(
                    "ally_companion.features.mods.search.search_thunderstore_mods",
                    return_value=[{"name": "HollowMod", "package": "Author-HollowMod", "downloads": 50}],
                ),
                mock.patch("ally_companion.features.mods.search.search_nexus_mods", return_value=[]),
            ):
                cat_lovely = search_mods("Lovely", "", online=True)["results"]
                cat_everest = search_mods("Everest", "", online=True)["results"]
                cat_lumafly = search_mods("Lumafly", "Hollow Knight", online=True)["results"]
            self.assertTrue(any("Lovely" in c["name"] for c in cat_lovely), cat_lovely)
            self.assertTrue(any("Everest" in c["name"] for c in cat_everest), cat_everest)
            self.assertTrue(any(c["name"] == "HollowMod" for c in cat_lumafly), cat_lumafly)

        # 3. Multi-file BG3 (.pak + info.json), Cyberpunk (.archive + .archive.xl & multi-.archive), and hybrid mod profile roundtrip
        with tempfile.TemporaryDirectory() as tmp_mf:
            mf_root = Path(tmp_mf)
            mf_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[],
                backup_root=str(mf_root / "AllyCompanion"),
                user_profile=str(mf_root / "User"),
            )
            mf_tx = _TempHandheldTransport()

            # (a) Multi-file BG3 (.pak + info.json) preserves pre-existing Mods/info.json and supports full lifecycle
            bg3_game = mf_root / "BG3"
            (bg3_game / "Mods").mkdir(parents=True)
            pre_info = bg3_game / "Mods" / "info.json"
            pre_info.write_text('{"PreExisting": true}', encoding="utf-8")

            dual_pak_zip = mf_root / "DualPakMod.zip"
            with zipfile.ZipFile(dual_pak_zip, "w") as zf:
                zf.writestr("PartA.pak", b"PAK_A_DATA")
                zf.writestr("PartB.pak", b"PAK_B_DATA")
                zf.writestr("info.json", '{"Mods": [{"Folder": "DualPakMod"}]}')

            with mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=mf_env):
                bg3_inst = install_mod_via_transport(
                    mf_tx,
                    dual_pak_zip,
                    game_name="Baldur's Gate 3",
                    install_dir=str(bg3_game),
                    adapter="bg3",
                    dry_run=False,
                )
                self.assertTrue(bg3_inst["ok"])
                self.assertEqual(pre_info.read_text(encoding="utf-8"), '{"PreExisting": true}')
                self.assertTrue((bg3_game / "Mods" / "PartA.pak").is_file())
                self.assertTrue((bg3_game / "Mods" / "PartB.pak").is_file())
                self.assertEqual(
                    [m["name"] for m in list_installed_mods(mf_tx, str(bg3_game), adapter="bg3")["mods"]],
                    ["DualPakMod"],
                )

                toggle_or_remove_mod_via_transport(
                    mf_tx,
                    game_name="Baldur's Gate 3",
                    install_dir=str(bg3_game),
                    adapter="bg3",
                    mod_name="DualPakMod",
                    action="disable",
                )
                self.assertFalse((bg3_game / "Mods" / "PartA.pak").exists())
                self.assertFalse((bg3_game / "Mods" / "PartB.pak").exists())

                toggle_or_remove_mod_via_transport(
                    mf_tx,
                    game_name="Baldur's Gate 3",
                    install_dir=str(bg3_game),
                    adapter="bg3",
                    mod_name="DualPakMod",
                    action="enable",
                )
                self.assertTrue((bg3_game / "Mods" / "PartA.pak").is_file())
                self.assertTrue((bg3_game / "Mods" / "PartB.pak").is_file())

                bg3_rem = toggle_or_remove_mod_via_transport(
                    mf_tx,
                    game_name="Baldur's Gate 3",
                    install_dir=str(bg3_game),
                    adapter="bg3",
                    mod_name="DualPakMod",
                    action="remove",
                )
                self.assertFalse((bg3_game / "Mods" / "PartA.pak").exists())
                self.assertFalse((bg3_game / "Mods" / "PartB.pak").exists())
                self.assertEqual(list_installed_mods(mf_tx, str(bg3_game), adapter="bg3")["mods"], [])

                rollback_mod_backup_via_transport(mf_tx, backup_id=bg3_rem["backup_id"], dry_run=False)
                self.assertTrue((bg3_game / "Mods" / "PartA.pak").is_file())
                self.assertTrue((bg3_game / "Mods" / "PartB.pak").is_file())

            # (b) Cyberpunk ArchiveXL pair (Mod.archive + Mod.archive.xl), multi-.archive, and hybrid mod profile roundtrip
            cp_dir = mf_root / "Cyberpunk2077"
            cp_dir.mkdir(parents=True)
            xl_zip = mf_root / "OutfitXL.zip"
            with zipfile.ZipFile(xl_zip, "w") as zf:
                zf.writestr("Outfit.archive", b"ARC_BYTES")
                zf.writestr("Outfit.archive.xl", b"factories: []\n")

            multi_arc_zip = mf_root / "MultiArcPack.zip"
            with zipfile.ZipFile(multi_arc_zip, "w") as zf:
                zf.writestr("BaseMesh.archive", b"MESH_A")
                zf.writestr("Rigging.archive", b"MESH_B")

            hyb_prof_zip = mf_root / "HybridProf.zip"
            with zipfile.ZipFile(hyb_prof_zip, "w") as zf:
                zf.writestr("r6/scripts/HybridProf/main.reds", "// hybrid script")
                zf.writestr("archive/pc/mod/HybridProf.archive", b"HYB_ARC")

            simple_arc_zip = mf_root / "SimpleArc.zip"
            with zipfile.ZipFile(simple_arc_zip, "w") as zf:
                zf.writestr("SimpleArc.archive", b"SIMPLE_ARC")

            with mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=mf_env):
                install_mod_via_transport(
                    mf_tx,
                    xl_zip,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    dry_run=False,
                )
                self.assertTrue((cp_dir / "archive" / "pc" / "mod" / "Outfit.archive").is_file())
                self.assertTrue((cp_dir / "archive" / "pc" / "mod" / "Outfit.archive.xl").is_file())

                # Removing via 'Outfit.archive' alias removes BOTH .archive and .archive.xl with zero orphans
                toggle_or_remove_mod_via_transport(
                    mf_tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="Outfit.archive",
                    action="remove",
                )
                self.assertFalse((cp_dir / "archive" / "pc" / "mod" / "Outfit.archive").exists())
                self.assertFalse((cp_dir / "archive" / "pc" / "mod" / "Outfit.archive.xl").exists())

                # Multi-.archive lifecycle
                install_mod_via_transport(
                    mf_tx,
                    multi_arc_zip,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    dry_run=False,
                )
                toggle_or_remove_mod_via_transport(
                    mf_tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="MultiArcPack",
                    action="disable",
                )
                self.assertFalse((cp_dir / "archive" / "pc" / "mod" / "BaseMesh.archive").exists())
                self.assertFalse((cp_dir / "archive" / "pc" / "mod" / "Rigging.archive").exists())
                toggle_or_remove_mod_via_transport(
                    mf_tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="MultiArcPack",
                    action="remove",
                )

                # Hybrid multi-tree mod + SimpleArc profile save/apply roundtrip
                install_mod_via_transport(
                    mf_tx,
                    hyb_prof_zip,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    dry_run=False,
                )
                install_mod_via_transport(
                    mf_tx,
                    simple_arc_zip,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    dry_run=False,
                )
                prof_all = save_mod_profile(
                    mf_tx,
                    game_id="1091500",
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    profile_name="all_active",
                )
                self.assertEqual(prof_all["enabled_mods"], ["HybridProf", "SimpleArc.archive"])

                toggle_or_remove_mod_via_transport(
                    mf_tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="HybridProf",
                    action="disable",
                )
                prof_min = save_mod_profile(
                    mf_tx,
                    game_id="1091500",
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    profile_name="minimal_only",
                )
                self.assertEqual(prof_min["enabled_mods"], ["SimpleArc.archive"])
                self.assertEqual(prof_min["disabled_mods"], ["HybridProf"])

                # Apply all_active -> restores BOTH r6/scripts and HybridProf.archive
                apply_mod_profile(
                    mf_tx,
                    game_id="1091500",
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    profile_name="all_active",
                    dry_run=False,
                )
                self.assertTrue((cp_dir / "r6" / "scripts" / "HybridProf" / "main.reds").is_file())
                self.assertTrue((cp_dir / "archive" / "pc" / "mod" / "HybridProf.archive").is_file())

                # Apply minimal_only -> disables BOTH r6/scripts and HybridProf.archive cleanly (never torn in half)
                apply_mod_profile(
                    mf_tx,
                    game_id="1091500",
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    profile_name="minimal_only",
                    dry_run=False,
                )
                self.assertFalse((cp_dir / "r6" / "scripts" / "HybridProf" / "main.reds").exists())
                self.assertFalse((cp_dir / "archive" / "pc" / "mod" / "HybridProf.archive").exists())

                # Subsequent remove still works cleanly with zero orphans
                toggle_or_remove_mod_via_transport(
                    mf_tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="HybridProf",
                    action="remove",
                )
                self.assertEqual(
                    [m["name"] for m in list_installed_mods(mf_tx, str(cp_dir), adapter="cyberpunk")["mods"]],
                    ["SimpleArc.archive"],
                )

        # 4. Boolean port rejection + malformed persisted devices sanitization + ES-DE gamelist symlink skip
        cfg_b = CompanionConfig()
        for bool_p in (True, False):
            with self.assertRaises(SafetyViolationError):
                cfg_b.upsert_device(host="192.168.1.30", port=bool_p)  # type: ignore[arg-type]
            with self.assertRaises(SafetyViolationError):
                send_wake_on_lan("AA:BB:CC:DD:EE:FF", "192.168.1.255", port=bool_p)  # type: ignore[arg-type]

        prev_cdir = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
        with tempfile.TemporaryDirectory() as tmp_cd:
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = tmp_cd
            try:
                (Path(tmp_cd) / "config.json").write_text(
                    json.dumps(
                        {
                            "mode": "remote_ssh",
                            "devices": [
                                {
                                    "id": "ally-main",
                                    "name": "Main Ally",
                                    "mode": "invalid_mode",
                                    "host": "-oProxyCommand=calc.exe",
                                    "ssh_user": "player;evil",
                                    "port": "not_a_number",
                                    "data_root": r"C:\Windows\System32",
                                },
                                {
                                    "id": "ally-clean",
                                    "name": "Clean Ally",
                                    "mode": "remote_ssh",
                                    "host": "192.168.1.90",
                                    "ssh_user": "Player",
                                    "port": True,
                                },
                            ],
                        }
                    ),
                    encoding="utf-8",
                )
                loaded_cfg = load_config()
                sel1 = loaded_cfg.select_device("ally-main")
                self.assertEqual(sel1["mode"], "remote_ssh")
                self.assertEqual(sel1["host"], "")
                self.assertEqual(sel1["ssh_user"], "")
                self.assertEqual(sel1["port"], 22)
                self.assertEqual(sel1["data_root"], "")
                sel2 = loaded_cfg.select_device("ally-clean")
                self.assertEqual(sel2["port"], 22)
                self.assertEqual(sel2["host"], "192.168.1.90")
                save_config(loaded_cfg)

                # In-memory mutation with bad port raises SafetyViolationError (never unhandled ValueError)
                loaded_cfg.devices = [{"id": "bad-mem", "name": "Bad", "mode": "remote_ssh", "host": "192.168.1.9", "port": "abc"}]
                with self.assertRaises(SafetyViolationError):
                    loaded_cfg.select_device("bad-mem")
            finally:
                if prev_cdir is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cdir

        # ES-DE standalone gamelists symlinked system directory is skipped by audit_emudeck
        with tempfile.TemporaryDirectory() as tmp_es:
            es_home = Path(tmp_es) / "User"
            gl_base = es_home / "ES-DE" / "gamelists"
            gl_base.mkdir(parents=True)
            ext_target = Path(tmp_es) / "ExternalTarget"
            ext_target.mkdir()
            (ext_target / "gamelist.xml").write_text("<not_closed>", encoding="utf-8")
            os.symlink(ext_target, gl_base / "snes")
            es_env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[],
                backup_root=str(Path(tmp_es) / "AllyCompanion"),
                user_profile=str(es_home),
            )
            es_tx = _TempHandheldTransport()
            orig_es_py = es_tx.run_python

            def _inject_es_userprof(script: str, timeout: int = 30) -> CommandResult:
                return orig_es_py(f"import os as _os\n_os.environ['USERPROFILE'] = {json.dumps(str(es_home))}\n" + script, timeout=timeout)

            with (
                mock.patch("ally_companion.features.emudeck.discover_environment", return_value=es_env),
                mock.patch.object(es_tx, "run_python", side_effect=_inject_es_userprof),
            ):
                es_rep = audit_emudeck(es_tx)
            self.assertEqual(es_rep["invalid_gamelists"], [])

    def test_round5_disabled_mod_upgrade_and_rollback_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup_root = root / "AllyCompanion"
            backup_root.mkdir()
            tx = _TempHandheldTransport()
            env = DiscoveredEnvironment(
                username="Player",
                steam_path="",
                steam_libraries=[],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "D", "free_bytes": 100 * 1024**3, "total_bytes": 256 * 1024**3}],
                backup_root=str(backup_root),
                user_profile=str(root / "User"),
            )

            # 1. Single-folder SMAPI mod: install v1 -> disable -> upgrade to v2 -> toggle -> rollback
            stardew_dir = root / "Stardew Valley"
            (stardew_dir / "Mods").mkdir(parents=True)
            v1_zip = root / "LookupAnything_v1.zip"
            with zipfile.ZipFile(v1_zip, "w") as zf:
                zf.writestr(
                    "LookupAnything/manifest.json",
                    json.dumps({"Name": "Lookup Anything", "Version": "1.0.0", "UniqueID": "Pathoschild.LookupAnything"}),
                )
                zf.writestr("LookupAnything/LookupAnything.dll", b"DLL_V1")
                zf.writestr("LookupAnything/old_v1.txt", b"LEGACY_V1")

            v2_zip = root / "LookupAnything_v2.zip"
            with zipfile.ZipFile(v2_zip, "w") as zf:
                zf.writestr(
                    "LookupAnything/manifest.json",
                    json.dumps({"Name": "Lookup Anything", "Version": "2.0.0", "UniqueID": "Pathoschild.LookupAnything"}),
                )
                zf.writestr("LookupAnything/LookupAnything.dll", b"DLL_V2")
                zf.writestr("LookupAnything/new_v2.txt", b"FRESH_V2")

            with mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=env):
                install_mod_via_transport(
                    tx,
                    v1_zip,
                    game_id="413150",
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    dry_run=False,
                )
                toggle_or_remove_mod_via_transport(
                    tx,
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    mod_name="LookupAnything",
                    action="disable",
                    dry_run=False,
                )
                self.assertTrue((stardew_dir / "Mods.disabled" / "LookupAnything" / "old_v1.txt").is_file())

                dry_up = install_mod_via_transport(
                    tx,
                    v2_zip,
                    game_id="413150",
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    dry_run=True,
                )
                self.assertTrue(dry_up["will_overwrite"])
                self.assertGreaterEqual(dry_up["overwrite_count"], 3)

                up_res = install_mod_via_transport(
                    tx,
                    v2_zip,
                    game_id="413150",
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    dry_run=False,
                )
                self.assertTrue(up_res["backup_id"])
                self.assertIn("_overwrite_", up_res["backup_id"])
                listed = list_installed_mods(tx, install_dir=str(stardew_dir), adapter="smapi")["mods"]
                self.assertEqual(
                    [(m["name"], m["enabled"], m["version"]) for m in listed],
                    [("LookupAnything", True, "2.0.0")],
                )

                # Post-upgrade disable and enable toggles must succeed without collision
                toggle_or_remove_mod_via_transport(
                    tx,
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    mod_name="LookupAnything",
                    action="disable",
                    dry_run=False,
                )
                toggle_or_remove_mod_via_transport(
                    tx,
                    game_name="Stardew Valley",
                    install_dir=str(stardew_dir),
                    adapter="smapi",
                    mod_name="LookupAnything",
                    action="enable",
                    dry_run=False,
                )

                # Rollback overwrite backup restores disabled v1 cleanly with zero active v2 remnants
                rb_nt = rollback_mod_backup_via_transport(
                    tx,
                    backup_id=up_res["backup_id"],
                    dry_run=False,
                )
                self.assertTrue(rb_nt["ok"])
                self.assertFalse((stardew_dir / "Mods" / "LookupAnything").exists())
                self.assertTrue((stardew_dir / "Mods.disabled" / "LookupAnything" / "old_v1.txt").is_file())
                self.assertFalse((stardew_dir / "Mods.disabled" / "LookupAnything" / "new_v2.txt").exists())
                listed_after_rb = list_installed_mods(tx, install_dir=str(stardew_dir), adapter="smapi")["mods"]
                self.assertEqual(
                    [(m["name"], m["enabled"], m["version"]) for m in listed_after_rb],
                    [("LookupAnything", False, "1.0.0")],
                )

                # 2. Tracked Cyberpunk multi-tree mod: install v1 -> disable -> rollback initial install leaves zero .disabled orphans
                cp_dir = root / "Cyberpunk 2077"
                cp_dir.mkdir()
                cp_v1_zip = root / "CyberTweaks.zip"
                with zipfile.ZipFile(cp_v1_zip, "w") as zf:
                    zf.writestr("r6/scripts/CyberTweaks/core.reds", b"CORE_V1")
                    zf.writestr("r6/scripts/CyberTweaks/legacy_only.reds", b"LEGACY_ONLY_V1")

                cp_inst1 = install_mod_via_transport(
                    tx,
                    cp_v1_zip,
                    game_id="1091500",
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    dry_run=False,
                )
                toggle_or_remove_mod_via_transport(
                    tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="CyberTweaks",
                    action="disable",
                    dry_run=False,
                )
                self.assertTrue(
                    (cp_dir / ".ally_companion_mods" / ".disabled" / "CyberTweaks" / "r6" / "scripts" / "CyberTweaks" / "core.reds").is_file()
                )
                rb_cp_init = rollback_mod_backup_via_transport(tx, backup_id=cp_inst1["backup_id"], dry_run=False)
                self.assertTrue(rb_cp_init["ok"])
                self.assertFalse((cp_dir / ".ally_companion_mods").exists())
                self.assertFalse((cp_dir / "r6" / "scripts" / "CyberTweaks" / "core.reds").exists())

                # 3. Tracked Cyberpunk multi-tree mod: install v1 -> disable -> upgrade to v2 -> disable/enable -> rollback
                install_mod_via_transport(
                    tx,
                    cp_v1_zip,
                    game_id="1091500",
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    dry_run=False,
                )
                toggle_or_remove_mod_via_transport(
                    tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="CyberTweaks",
                    action="disable",
                    dry_run=False,
                )

                cp_v2_zip = root / "CyberTweaks_update" / "CyberTweaks.zip"
                cp_v2_zip.parent.mkdir()
                with zipfile.ZipFile(cp_v2_zip, "w") as zf:
                    zf.writestr("r6/scripts/CyberTweaks/core.reds", b"CORE_V2")
                    zf.writestr("r6/scripts/CyberTweaks/new_only.reds", b"NEW_ONLY_V2")

                cp_up = install_mod_via_transport(
                    tx,
                    cp_v2_zip,
                    game_id="1091500",
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    dry_run=False,
                )
                self.assertIn("_overwrite_", cp_up["backup_id"])
                t_meta_v2 = json.loads((cp_dir / ".ally_companion_mods" / "CyberTweaks.json").read_text(encoding="utf-8"))
                self.assertTrue(t_meta_v2["enabled"])
                self.assertNotIn("r6/scripts/CyberTweaks/legacy_only.reds", t_meta_v2["files"])
                self.assertIn("r6/scripts/CyberTweaks/new_only.reds", t_meta_v2["files"])

                # Disabling and re-enabling v2 must NOT resurrect removed legacy_only.reds
                toggle_or_remove_mod_via_transport(
                    tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="CyberTweaks",
                    action="disable",
                    dry_run=False,
                )
                toggle_or_remove_mod_via_transport(
                    tx,
                    game_name="Cyberpunk 2077",
                    install_dir=str(cp_dir),
                    adapter="cyberpunk",
                    mod_name="CyberTweaks",
                    action="enable",
                    dry_run=False,
                )
                self.assertFalse((cp_dir / "r6" / "scripts" / "CyberTweaks" / "legacy_only.reds").exists())
                self.assertEqual((cp_dir / "r6" / "scripts" / "CyberTweaks" / "core.reds").read_bytes(), b"CORE_V2")

                # Rolling back overwrite backup restores disabled v1 and removes v2 new_only.reds
                rb_cp_ow = rollback_mod_backup_via_transport(tx, backup_id=cp_up["backup_id"], dry_run=False)
                self.assertTrue(rb_cp_ow["ok"])
                self.assertFalse((cp_dir / "r6" / "scripts" / "CyberTweaks" / "new_only.reds").exists())
                self.assertFalse((cp_dir / "r6" / "scripts" / "CyberTweaks" / "core.reds").exists())
                dis_v1_root = cp_dir / ".ally_companion_mods" / ".disabled" / "CyberTweaks" / "r6" / "scripts" / "CyberTweaks"
                self.assertEqual((dis_v1_root / "core.reds").read_bytes(), b"CORE_V1")
                self.assertEqual((dis_v1_root / "legacy_only.reds").read_bytes(), b"LEGACY_ONLY_V1")

    def test_round5_pure_balatro_lovely_patch_flattening_and_legacy_top_level_load_config_sanitization(self) -> None:
        from ally_companion.config import load_config
        from ally_companion.features.mods.archive import detect_single_mod_root_prefix
        from ally_companion.features.mods.engines import (
            _build_archive_install_plan,
            remove_or_toggle_mod,
        )
        from ally_companion.transport.ssh import SshTransport

        # 1. Pure Balatro lovely/*.toml patch archive (without root lovely.toml or .lua) flattens cleanly
        self.assertEqual(
            detect_single_mod_root_prefix(
                ["BalatroPatch/lovely/cards.toml", "BalatroPatch/README.md"],
                adapter="balatro",
            ),
            "BalatroPatch",
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bal_zip = root / "BalatroPatch_1.2.zip"
            with zipfile.ZipFile(bal_zip, "w") as zf:
                zf.writestr("BalatroPatch/lovely/cards.toml", '[manifest]\nversion = "1.2.0"\n')
                zf.writestr("BalatroPatch/README.md", "Patch notes")
            _sum, _fom, m_name, pairs, route_inst = _build_archive_install_plan(
                bal_zip,
                adapter="balatro",
                fomod_selections=None,
                max_bytes=100 * 1024**2,
            )
            self.assertFalse(route_inst)
            self.assertEqual(m_name, "BalatroPatch")
            self.assertEqual(
                dict(pairs)["BalatroPatch/lovely/cards.toml"],
                "BalatroPatch/lovely/cards.toml",
            )

            # Local remove_or_toggle_mod blocks active+disabled folder collision instead of nesting
            mods_d = root / "Mods"
            dis_d = root / "Mods.disabled"
            (mods_d / "CollideMod").mkdir(parents=True)
            (dis_d / "CollideMod").mkdir(parents=True)
            with self.assertRaises(SafetyViolationError):
                remove_or_toggle_mod(
                    target_mod_dir=mods_d,
                    mod_name="CollideMod",
                    action="disable",
                    backup_root=root / "Bkp",
                )
            with self.assertRaises(SafetyViolationError):
                remove_or_toggle_mod(
                    target_mod_dir=mods_d,
                    mod_name="CollideMod",
                    action="enable",
                    backup_root=root / "Bkp",
                )

            # 2. Legacy top-level config.json (no 'devices' array) + tampered custom_mod_targets sanitized on load_config()
            cfg_dir_tmp = root / "legacy_cfg"
            cfg_dir_tmp.mkdir()
            (cfg_dir_tmp / "config.json").write_text(
                json.dumps(
                    {
                        "mode": "unexpected_mode",
                        "host": "-oProxyCommand=calc.exe",
                        "ssh_user": "player;injected",
                        "ssh_key": "-oLocalCommand=evil",
                        "port": True,
                        "data_root": r"C:\Windows\System32",
                        "pc_streaming_host": "host`evil`",
                        "xbox_remote_play_client": "unknown_client",
                        "custom_mod_targets": [
                            {"name": "TamperedSystem", "install_dir": r"C:\Windows\System32", "adapter": "generic"},
                            {"name": "BalatroCustom", "install_dir": r"D:\Games\Balatro", "adapter": "Lovely"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            prev_cdir = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(cfg_dir_tmp)
            try:
                loaded = load_config()
                self.assertEqual(loaded.mode, "remote_ssh")
                self.assertEqual(loaded.host, "")
                self.assertEqual(loaded.ssh_user, "")
                self.assertEqual(loaded.ssh_key, "")
                self.assertEqual(loaded.port, 22)
                self.assertEqual(loaded.data_root, "")
                self.assertEqual(loaded.pc_streaming_host, "")
                self.assertEqual(loaded.xbox_remote_play_client, "xbox_app")
                self.assertEqual(len(loaded.custom_mod_targets or []), 1)
                assert loaded.custom_mod_targets is not None
                self.assertEqual(loaded.custom_mod_targets[0]["name"], "BalatroCustom")
                self.assertEqual(loaded.custom_mod_targets[0]["adapter"], "balatro")
            finally:
                if prev_cdir is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cdir

            # Direct SshTransport._base_cmd also rejects leading-dash ssh_key injection
            bad_tx = SshTransport(host="192.168.1.45", ssh_user="Player", ssh_key="-oProxyCommand=calc.exe")
            with self.assertRaises(SafetyViolationError):
                bad_tx._base_cmd()


if __name__ == "__main__":
    unittest.main()
