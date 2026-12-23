import sys
import unittest
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ally_companion.config import CompanionConfig
from ally_companion.discovery.hardware import classify_handheld_model, parse_wmi_hardware_json
from ally_companion.discovery.paths import (
    parse_emudeck_settings_ps1,
    parse_es_de_settings_xml,
    parse_libraryfolders_vdf,
)
from ally_companion.features.controller import inspect_controller_profiles
from ally_companion.features.mods.discovery import discover_moddable_games, is_anti_cheat_protected
from ally_companion.features.presets import _INSPECT_PRESETS_PS, build_preset_powershell_script
from ally_companion.features.snapshot import _BATCHED_OVERVIEW_PAYLOAD
from ally_companion.features.storage import parse_appmanifest_acf
from ally_companion.features.streaming import _PREFLIGHT_REMOTE_SNIPPET
from ally_companion.transport.base import CommandResult


@dataclass
class FakeTransport:
    python_outputs: list[str]
    ps_outputs: list[str]
    mode_name: str = "fake"
    target_label: str = "Fake Handheld"

    def probe(self) -> dict:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        out = self.ps_outputs.pop(0) if self.ps_outputs else "{}"
        return CommandResult(0, out, "")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        out = self.python_outputs.pop(0) if self.python_outputs else "{}"
        return CommandResult(0, out, "")


class TestDiscoveryAndHardware(unittest.TestCase):
    def test_handheld_classification_variants(self) -> None:
        cls, name, adv = classify_handheld_model("ASUSTeK COMPUTER INC.", "ROG Ally RC71L_RC71L")
        self.assertEqual(cls, "rog_ally_z1")
        self.assertIn("RC71L", name)
        self.assertTrue(len(adv) >= 1)

        cls2, _name2, adv2 = classify_handheld_model("ASUSTeK COMPUTER INC.", "ROG Ally X RC72LA_RC72LA")
        self.assertEqual(cls2, "rog_ally_x")
        self.assertEqual(adv2, [])

        cls3, name3, _ = classify_handheld_model("LENOVO", "Legion Go 8APU1")
        self.assertEqual(cls3, "legion_go")
        self.assertIn("Legion Go", name3)

        prof = parse_wmi_hardware_json('{"manufacturer":"MSI","model":"Claw A1M","total_ram_gb":16.0,"os_caption":"Windows 11"}')
        self.assertEqual(prof.device_class, "msi_claw")

    def test_vdf_and_acf_parsers(self) -> None:
        vdf = '"libraryfolders"\n{\n "0"\n {\n  "path" "C:\\\\Program Files (x86)\\\\Steam"\n }\n "1"\n {\n  "path" "D:\\\\SteamLibrary"\n }\n}'
        self.assertEqual(parse_libraryfolders_vdf(vdf), [r"C:\Program Files (x86)\Steam", r"D:\SteamLibrary"])

        acf = '"AppState"\n{\n "appid" "413150"\n "name" "Stardew Valley"\n "SizeOnDisk" "650000000"\n}'
        parsed = parse_appmanifest_acf(acf)
        self.assertEqual(parsed["appid"], "413150")
        self.assertEqual(parsed["name"], "Stardew Valley")

    def test_anti_cheat_and_user_exclusions(self) -> None:
        self.assertTrue(is_anti_cheat_protected("Genshin Impact"))
        self.assertTrue(is_anti_cheat_protected("VALORANT"))
        self.assertFalse(is_anti_cheat_protected("Stardew Valley"))

        env_json = (
            '{"username":"player","user_profile":"C:\\\\Users\\\\player","steam_path":"C:\\\\Steam",'
            '"steam_libraries":["C:\\\\Steam"],"xbox_roots":[],"emulation_roots":[],'
            '"volumes":[{"letter":"C","root":"C:\\\\","fs":"NTFS","label":"OS","free_bytes":1000,"total_bytes":2000}]}'
        )
        games_json = (
            '[{"store":"steam","id":"413150","name":"Stardew Valley","drive":"C","library":"C:\\\\Steam","install_dir":"C:\\\\Steam\\\\Stardew","size_bytes":100},'
            '{"store":"steam","id":"999999","name":"Genshin Impact","drive":"C","library":"C:\\\\Steam","install_dir":"C:\\\\Genshin","size_bytes":100},'
            '{"store":"steam","id":"111111","name":"Custom Hidden Game","drive":"C","library":"C:\\\\Steam","install_dir":"C:\\\\Hidden","size_bytes":100}]'
        )
        fake = FakeTransport(python_outputs=[env_json, games_json], ps_outputs=[])
        result = discover_moddable_games(fake, user_excluded=["Custom Hidden Game"])
        self.assertEqual([g["name"] for g in result["active"]], ["Stardew Valley"])
        self.assertEqual({g["name"] for g in result["excluded"]}, {"Genshin Impact", "Custom Hidden Game"})

    def test_pairing_computer_is_default_mode(self) -> None:
        cfg = CompanionConfig()
        self.assertEqual(cfg.mode, "remote_ssh")
        self.assertEqual(cfg.resolved_mode(), "remote_ssh")

    def test_rc73_xbox_ally_x_vs_xbox_ally_classification(self) -> None:
        cls_x, name_x, adv_x = classify_handheld_model(
            "ASUSTeK COMPUTER INC.",
            "ROG Xbox Ally X RC73XA_RC73XA",
        )
        self.assertEqual(cls_x, "rog_xbox_ally_x")
        self.assertEqual(name_x, "ASUS ROG Xbox Ally X (RC73XA)")
        self.assertEqual(adv_x, [])

        cls_base, name_base, adv_base = classify_handheld_model(
            "ASUSTeK COMPUTER INC.",
            "ROG Xbox Ally RC73YA_RC73YA",
        )
        self.assertEqual(cls_base, "rog_xbox_ally")
        self.assertEqual(name_base, "ASUS ROG Xbox Ally (RC73YA)")
        self.assertEqual(adv_base, [])

    def test_case_insensitive_steam_vdf_dedup_and_emudeck_utf8_bom_rootless_xml(self) -> None:
        vdf = (
            '"libraryfolders"\n{\n'
            ' "0"\n {\n  "path" "c:\\\\program files (x86)\\\\steam"\n }\n'
            ' "1"\n {\n  "path" "C:\\\\Program Files (x86)\\\\Steam"\n }\n'
            ' "2"\n {\n  "path" "D:\\\\SteamLibrary"\n }\n}\n'
        )
        self.assertEqual(
            parse_libraryfolders_vdf(vdf),
            [r"C:\Program Files (x86)\Steam", r"D:\SteamLibrary"],
        )

        bom_ps1 = "\ufeff$emulationPath = 'D:\\Emulation'\n$romsPath = 'D:\\Emulation\\roms'\n"
        self.assertEqual(parse_emudeck_settings_ps1(bom_ps1), [r"D:\Emulation"])

        rootless_es_xml = (
            '\ufeff<?xml version="1.0"?>\n'
            '<bool name="SplashScreen" value="true" />\n'
            '<string name="ROMDirectory" value="D:\\Emulation\\roms" />\n'
        )
        self.assertEqual(parse_es_de_settings_xml(rootless_es_xml), [r"D:\Emulation"])

    def test_powercfg_qh_zero_pnp_signed_driver_and_moonlight_reg_sz_flags(self) -> None:
        import json as _json
        import subprocess

        self.assertIn("powercfg /qh", _INSPECT_PRESETS_PS)
        self.assertNotIn("powercfg /query", _INSPECT_PRESETS_PS)
        self.assertIn("powercfg /qh", build_preset_powershell_script("hibernate_on_power_button"))
        self.assertIn('"/qh"', _BATCHED_OVERVIEW_PAYLOAD)
        self.assertNotIn("Win32_PnPSignedDriver", _BATCHED_OVERVIEW_PAYLOAD)

        src_root = Path(__file__).resolve().parents[1] / "src"
        for py_file in src_root.rglob("*.py"):
            self.assertNotIn("Win32_PnPSignedDriver", py_file.read_text(encoding="utf-8"))

        probe_harness = (
            "import json, os, sys, types\n"
            "fake_vals = [('fps', 120, 4), ('bitrate', 40000, 4), ('framepacing', 'true', 1), ('vsync', 'false', 1)]\n"
            "class _FakeKey:\n"
            "    def __enter__(self): return self\n"
            "    def __exit__(self, *a): return False\n"
            "def _enum_val(k, idx):\n"
            "    if idx >= len(fake_vals): raise OSError('done')\n"
            "    return fake_vals[idx]\n"
            "sys.modules['winreg'] = types.SimpleNamespace(HKEY_CURRENT_USER=1, OpenKey=lambda *a, **kw: _FakeKey(), EnumValue=_enum_val)\n"
            + _PREFLIGHT_REMOTE_SNIPPET
            + "\nprint(json.dumps(probe_streaming_preflight()))\n"
        )
        proc = subprocess.run([sys.executable, "-c", probe_harness], capture_output=True, text=True, check=True)
        res = _json.loads(proc.stdout)
        self.assertEqual(res["moonlight_settings"]["fps"], 120)
        self.assertEqual(res["moonlight_settings"]["bitrate"], 40000)
        self.assertIs(res["moonlight_settings"]["framePacing"], True)
        self.assertIs(res["moonlight_settings"]["framepacing"], True)
        self.assertIs(res["moonlight_settings"]["vsync"], False)

    def test_uwp_armoury_crate_se_controller_profiles_discovered_readonly(self) -> None:
        import os as _os
        import subprocess
        import tempfile

        class _SubprocTransport:
            mode_name = "local_handheld"
            target_label = "Sandbox"

            def __init__(self, extra_env: dict[str, str]) -> None:
                self._env = extra_env

            def probe(self) -> dict:
                return {"ok": True}

            def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                return CommandResult(0, "{}", "")

            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                p = subprocess.run(
                    [sys.executable, "-X", "utf8", "-u", "-"],
                    input=script,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    env={**_os.environ, "PYTHONDONTWRITEBYTECODE": "1", **self._env},
                    timeout=timeout,
                    check=False,
                )
                return CommandResult(p.returncode, p.stdout, p.stderr)

        with tempfile.TemporaryDirectory() as tmp:
            lad = Path(tmp) / "LocalAppData"
            uwp_ls = lad / "Packages" / "B9ECED6F.ArmouryCrateSE_qmba6cd70vzyy" / "LocalState"
            (uwp_ls / "ConsoleGameProfile").mkdir(parents=True)
            (uwp_ls / "GamePadCustomize").mkdir(parents=True)
            (uwp_ls / "ConsoleGameProfile" / "profile1.xml").write_text("<profile/>", encoding="utf-8")
            (uwp_ls / "GamePadCustomize" / "gamepad1.json").write_text('{"mode":"gamepad"}', encoding="utf-8")

            tx = _SubprocTransport({"LOCALAPPDATA": str(lad), "USERPROFILE": str(Path(tmp))})
            info = inspect_controller_profiles(tx)
            self.assertTrue(info["ok"])
            self.assertTrue(info["oem_suites"]["armoury_crate_se"])
            labels = {s["label"] for s in info["sources"]}
            self.assertIn("Armoury Crate SE Game Profiles", labels)
            self.assertIn("Armoury Crate SE Gamepad Profiles", labels)

    def test_detect_hardware_profile_queries_baseboard_and_triggers_rc71l_storage_advisory(self) -> None:
        import json as _json
        from unittest import mock

        from ally_companion.discovery.hardware import detect_hardware_profile
        from ally_companion.features.storage import preview_or_move_steam_game

        captured_ps: list[str] = []

        class _RecordingPsTransport(FakeTransport):
            def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                captured_ps.append(script)
                return super().run_powershell(script, timeout=timeout)

        generic_model_rc71l_json = _json.dumps({
            "manufacturer": "ASUSTeK COMPUTER INC.",
            "model": "System Product Name",
            "system_family": "ROG Ally",
            "baseboard_product": "RC71L",
            "bios_version": "RC71L.341",
            "gpu_name": "AMD Radeon Graphics",
            "total_ram_bytes": 16 * (1024**3),
            "total_ram_gb": 16.0,
            "os_caption": "Microsoft Windows 11 Home",
            "os_build": "26200",
        })

        tx = _RecordingPsTransport(
            python_outputs=['{"ok": true, "files": 12, "bytes": 42949672960}'],
            ps_outputs=[generic_model_rc71l_json, "explorer"],
        )
        hw = detect_hardware_profile(tx)
        self.assertEqual(hw.device_class, "rog_ally_z1")
        self.assertIn("Win32_BaseBoard", captured_ps[0])
        self.assertIn("Win32_BIOS", captured_ps[0])
        self.assertIn("Win32_VideoController", captured_ps[0])

        tx_move = _RecordingPsTransport(
            python_outputs=['{"ok": true, "files": 12, "bytes": 42949672960}'],
            ps_outputs=[generic_model_rc71l_json, "explorer"],
        )
        fake_inv = {
            "steam_running": False,
            "steam_path": r"C:\Program Files (x86)\Steam",
            "steam_libraries": [r"C:\Program Files (x86)\Steam"],
            "volumes": [
                {"letter": "C", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 512 * 1024**3},
                {"letter": "D", "fs": "exFAT", "free_bytes": 200 * 1024**3, "total_bytes": 512 * 1024**3},
            ],
            "games": [
                {
                    "store": "steam",
                    "id": "1091500",
                    "name": "Large Game",
                    "drive": "C",
                    "library": r"C:\Program Files (x86)\Steam",
                    "installdir": "LargeGame",
                    "install_dir": r"C:\Program Files (x86)\Steam\steamapps\common\LargeGame",
                    "acf_path": r"C:\Program Files (x86)\Steam\steamapps\appmanifest_1091500.acf",
                    "size_bytes": 40 * 1024**3,
                }
            ],
        }
        with mock.patch("ally_companion.features.storage.list_installed_games", return_value=fake_inv):
            preview = preview_or_move_steam_game(
                tx_move,
                appid="1091500",
                dest_drive_letter="D",
                dry_run=True,
            )
        self.assertTrue(any("RC71L" in adv for adv in preview["advisories"]), preview["advisories"])


if __name__ == "__main__":
    unittest.main()
