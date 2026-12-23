"""Unit and simulator-subprocess tests for Wave A hardware hardening, long paths, CLIXML, and SD migration."""

from __future__ import annotations

import ast
import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tokenize
import unittest
from pathlib import Path
from typing import Any

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

import ally_companion
from ally_companion import safety as long_paths_and_clixml
from ally_companion.discovery import handheld_profiles
from ally_companion.features import sd_formatter as sd_formatter_v2
from ally_companion.features.snapshot import collect_overview_snapshot
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult

ALLY_COMPANION_ROOT = Path(ally_companion.__file__).resolve().parents[2]
SIM_LIB_DIR = ALLY_COMPANION_ROOT / "tests" / "docker_ally_sim"
SHIM_V2_PATH = SIM_LIB_DIR / "powershell_shim.py"

def _from_hex(hex_str: str) -> str:
    return bytes.fromhex(hex_str).decode("ascii")


# Hex-encoded so the phrases this check forbids do not appear in this file.
BANNED_COPY_PHRASES = (
    _from_hex("6e6f6e2d746563686e6963616c"),
    _from_hex("6e6f6e746563686e6963616c"),
    _from_hex("6e6f74206b6e6f776c6564676561626c652061626f75742074656368"),
    _from_hex("666f7220626567696e6e657273"),
    _from_hex("6c617970656f706c65"),
    _from_hex("6c6179706572736f6e"),
)


def _find_fstring_backslash_expressions(py_source: str) -> list[tuple[int, str]]:
    """Detect Python 3.10/3.11-incompatible backslashes inside f-string ``{...}`` expressions."""
    violations: list[tuple[int, str]] = []
    reader = io.StringIO(py_source).readline
    for tok in tokenize.generate_tokens(reader):
        if tok.type != tokenize.STRING:
            continue
        raw = tok.string
        prefix_match = re.match(r"^([A-Za-z]+)", raw)
        prefix = prefix_match.group(1).lower() if prefix_match else ""
        if "f" not in prefix:
            continue
        quote_part = raw[len(prefix) :]
        q = quote_part[:3] if quote_part.startswith(('"""', "'''")) else quote_part[:1]
        body = quote_part[len(q) : -len(q)]
        idx = 0
        n = len(body)
        while idx < n:
            ch = body[idx]
            if ch == "{":
                if idx + 1 < n and body[idx + 1] == "{":
                    idx += 2
                    continue
                depth = 1
                start = idx + 1
                idx += 1
                in_str: str | None = None
                while idx < n and depth > 0:
                    c = body[idx]
                    if in_str is not None:
                        if c == "\\" and idx + 1 < n:
                            idx += 2
                            continue
                        if body.startswith(in_str, idx):
                            idx += len(in_str)
                            in_str = None
                            continue
                        idx += 1
                    else:
                        if body.startswith(('"""', "'''"), idx):
                            in_str = body[idx : idx + 3]
                            idx += 3
                            continue
                        if c in ('"', "'"):
                            in_str = c
                            idx += 1
                            continue
                        if c == "{":
                            depth += 1
                        elif c == "}":
                            depth -= 1
                            if depth == 0:
                                break
                        idx += 1
                expr = body[start:idx]
                if "\\" in expr:
                    violations.append((tok.start[0], expr))
            elif ch == "}" and idx + 1 < n and body[idx + 1] == "}":
                idx += 2
                continue
            idx += 1
    return violations


def _make_sd_preflight(
    *,
    is_admin: bool = True,
    system_drive: str = "C",
    user_profile: str = "",
    c_free_gib: float = 80.0,
    d_free_gib: float = 200.0,
    d_total_gib: float = 256.0,
    d_fs: str = "exFAT",
    d_label: str = "ALLY_SD",
    disk_number: int | None = 1,
    is_boot: bool = False,
    is_system: bool = False,
    is_efi: bool = False,
    has_pagefile: bool = False,
    is_os_volume: bool = False,
    is_readonly: bool = False,
    has_xbox_dirs: bool = False,
    gpt_type: str = "",
    bus_type: str = "SCSI",
    media_type: str = "Unspecified",
    processes: list[dict[str, str]] | None = None,
    extra_volumes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    gib = 1024**3
    vols: list[dict[str, Any]] = [
        {
            "letter": system_drive,
            "fs": "NTFS",
            "label": "OS",
            "free_bytes": int(c_free_gib * gib),
            "total_bytes": 512 * gib,
            "drive_type": "Fixed",
            "health_status": "Healthy",
        },
        {
            "letter": "D",
            "fs": d_fs,
            "label": d_label,
            "free_bytes": int(d_free_gib * gib),
            "total_bytes": int(d_total_gib * gib),
            "drive_type": "Removable",
            "health_status": "Healthy",
        },
    ]
    if extra_volumes:
        vols.extend(extra_volumes)
    return {
        "is_admin": is_admin,
        "on_ac": True,
        "system_drive": system_drive,
        "user_profile": user_profile,
        "volumes": vols,
        "target": {
            "exists": True,
            "volume_serial": "1A2B3C4D",
            "fs": d_fs,
            "label": d_label,
            "free_bytes": int(d_free_gib * gib),
            "total_bytes": int(d_total_gib * gib),
            "disk_number": disk_number,
            "partition_number": 1,
            "gpt_type": gpt_type,
            "bus_type": bus_type,
            "media_type": media_type,
            "is_boot": is_boot,
            "is_system": is_system,
            "is_offline": False,
            "is_readonly": is_readonly,
            "is_efi": is_efi,
            "has_pagefile": has_pagefile,
            "is_os_volume": is_os_volume,
            "has_xbox_dirs": has_xbox_dirs,
        },
        "processes": list(processes or [{"name": "explorer", "path": "C:\\Windows\\explorer.exe"}]),
    }


class _SimulatedSdTransport:
    """Executes real Python scripts in subprocesses and records PowerShell scripts & timeouts."""

    mode_name = "remote_ssh"
    target_label = "Simulated Handheld"

    def __init__(
        self,
        *,
        preflight_payload: dict[str, Any] | None = None,
        drive_roots: dict[str, Path] | None = None,
        fail_format_volume: bool = False,
        inject_clixml: bool = False,
    ) -> None:
        self.preflight_payload = preflight_payload or {}
        self.drive_roots = dict(drive_roots or {})
        self.fail_format_volume = fail_format_volume
        self.inject_clixml = inject_clixml
        self.ps_calls: list[tuple[str, int]] = []
        self.python_calls: list[tuple[str, int]] = []
        self.format_calls = 0
        self.volume_cache_flushes: list[str] = []

    def probe(self) -> dict[str, Any]:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def _wrap_clixml(self, json_text: str) -> str:
        if not self.inject_clixml:
            return json_text
        banner = (
            "#< CLIXML\r\n"
            '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
            '<Obj S="progress" RefId="0"><MS><I64 N="SourceId">1</I64>'
            "<PR N=\"Record\"><AV>Preparing modules for first use.</AV></PR></MS></Obj></Objs>\r\n"
        )
        trailer = (
            "\r\n#< CLIXML\r\n"
            '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
            '<Obj S="progress" RefId="1"><MS><PR N="Record"><AV>Completed.</AV></PR></MS></Obj></Objs>'
        )
        return banner + json_text + trailer

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        self.ps_calls.append((script, timeout))
        if "Format-Volume" in script:
            self.format_calls += 1
            if self.fail_format_volume:
                return CommandResult(1, "", "Format-Volume: Media write error on SD controller.")
            match = re.search(r"Format-Volume\s+-DriveLetter\s+'([A-Z])'", script)
            letter = match.group(1) if match else "D"
            lbl_m = re.search(r"-NewFileSystemLabel\s+'([^']*)'", script)
            label = lbl_m.group(1) if lbl_m else ""
            if letter in self.drive_roots:
                d_root = self.drive_roots[letter]
                for child in list(d_root.iterdir()):
                    if child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
            if isinstance(self.preflight_payload.get("target"), dict):
                self.preflight_payload["target"]["fs"] = "NTFS"
            out = {
                "ok": True,
                "drive_letter": letter,
                "fs": "NTFS",
                "label": label,
                "free_bytes": 256 * 1024**3,
                "total_bytes": 256 * 1024**3,
            }
            return CommandResult(0, self._wrap_clixml(json.dumps(out)), "")

        if "Write-VolumeCache" in script:
            m_wvc = re.search(r"Write-VolumeCache\s+-DriveLetter\s+'([A-Z])'", script)
            if m_wvc:
                self.volume_cache_flushes.append(m_wvc.group(1))
            return CommandResult(0, "", "")

        return CommandResult(0, self._wrap_clixml(json.dumps(self.preflight_payload)), "")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.python_calls.append((script, timeout))
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        proc = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-u", "-"],
            input=script,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=min(timeout, 120),
            env=env,
            check=False,
        )
        return CommandResult(proc.returncode, proc.stdout, proc.stderr)


class TestWaveACodeHygiene(unittest.TestCase):
    def test_zero_pii_banned_phrases_and_py310_fstring_backslashes(self) -> None:
        py_files = [
            Path(handheld_profiles.__file__).resolve(),
            Path(long_paths_and_clixml.__file__).resolve(),
            Path(sd_formatter_v2.__file__).resolve(),
            SHIM_V2_PATH,
            Path(__file__).resolve(),
        ]
        self.assertGreaterEqual(len(py_files), 5)
        for path in py_files:
            text = path.read_text(encoding="utf-8")

            low = text.lower()
            for phrase in BANNED_COPY_PHRASES:
                self.assertNotIn(phrase, low, f"Disallowed phrase {phrase!r} found in {path.name}")

            fstring_errs = _find_fstring_backslash_expressions(text)
            self.assertEqual(fstring_errs, [], f"Backslash in f-string expression in {path.name}: {fstring_errs}")

            tree = ast.parse(text, filename=str(path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and "import " in node.value:
                    try:
                        inner_errs = _find_fstring_backslash_expressions(node.value)
                    except tokenize.TokenError:
                        continue
                    self.assertEqual(
                        inner_errs,
                        [],
                        f"Backslash inside embedded script f-string in {path.name}: {inner_errs}",
                    )


class TestLongPathsAndClixml(unittest.TestCase):
    def test_win_long_path_drive_over_280_chars_dot_normalization_and_roundtrip(self) -> None:
        long_romfs = (
            "D:/Emulation/storage/eden/sdmc/atmosphere/contents/0100F2C0115B6000/"
            "romfs_staging/../romfs/Pack/Actor/./"
            "Weapon_Sword_070_Extended_Subfolder_Segment_Exceeding_Legacy_Max_Path_260_Limit/"
            "Material_HighResolution_Shader_Variant_Directory_Segment/"
            "Model/Weapon_Sword_070_HighPoly_Mesh_Texture_Bundle_Archive_Payload_Data.bfres.zs"
        )
        self.assertGreater(len(long_romfs), 300)

        ext = long_paths_and_clixml.win_long_path(long_romfs)
        self.assertTrue(ext.startswith("\\\\?\\D:\\Emulation\\storage\\eden\\"))
        self.assertNotIn("/", ext)
        self.assertNotIn("\\..\\", ext)
        self.assertNotIn("\\.\\", ext)
        self.assertGreater(len(ext), 280)

        # Idempotent even if already prefixed and containing dot segments
        re_ext = long_paths_and_clixml.win_long_path(ext + "\\..\\other_file.bfres.zs")
        self.assertTrue(re_ext.startswith("\\\\?\\D:\\"))
        self.assertTrue(re_ext.endswith("\\Model\\other_file.bfres.zs"))
        self.assertNotIn("..", re_ext)

        # Strip returns standard drive path
        stripped = long_paths_and_clixml.strip_win_long_path(ext)
        self.assertTrue(stripped.startswith("D:\\Emulation\\"))
        self.assertFalse(stripped.startswith("\\\\?\\"))
        self.assertEqual(long_paths_and_clixml.win_long_path(stripped), ext)

        # Bare drive root preserves trailing backslash so Win32 opens volume root directory
        self.assertEqual(long_paths_and_clixml.win_long_path("D:"), "\\\\?\\D:\\")
        self.assertEqual(long_paths_and_clixml.win_long_path("D:\\"), "\\\\?\\D:\\")
        self.assertEqual(long_paths_and_clixml.strip_win_long_path("\\\\?\\D:\\"), "D:\\")

    def test_win_long_path_unc_posix_device_and_32767_limit(self) -> None:
        unc = "\\\\nas-box\\game_backups\\2026\\..\\Switch/" + ("subdir_" * 40) + "\\save.bin"
        self.assertGreater(len(unc), 280)
        ext_unc = long_paths_and_clixml.win_long_path(unc)
        self.assertTrue(ext_unc.startswith("\\\\?\\UNC\\nas-box\\game_backups\\Switch\\"))
        self.assertNotIn("/", ext_unc)
        self.assertNotIn("2026", ext_unc)

        stripped_unc = long_paths_and_clixml.strip_win_long_path(ext_unc)
        self.assertTrue(stripped_unc.startswith("\\\\nas-box\\game_backups\\Switch\\"))
        self.assertEqual(long_paths_and_clixml.win_long_path(stripped_unc), ext_unc)

        # Slash-style UNC and extended prefixes
        self.assertEqual(
            long_paths_and_clixml.win_long_path("//server/share/dir/../rom.chd"),
            "\\\\?\\UNC\\server\\share\\rom.chd",
        )
        self.assertEqual(
            long_paths_and_clixml.strip_win_long_path("//?/UNC/server/share/rom.chd"),
            "\\\\server\\share\\rom.chd",
        )

        # POSIX paths and relative paths pass through unchanged
        for posix_p in ("/tmp/ally_sim/D/rom.nsp", "/var/folders/ab/cd/T/" + ("x" * 270), "relative/sub/file.txt", ""):
            self.assertEqual(long_paths_and_clixml.win_long_path(posix_p), posix_p)
            self.assertEqual(long_paths_and_clixml.strip_win_long_path(posix_p), posix_p)

        # Win32 device namespace stays \\.\...
        self.assertEqual(long_paths_and_clixml.win_long_path("\\\\.\\PHYSICALDRIVE1"), "\\\\.\\PHYSICALDRIVE1")

        # Up to 32,767 chars succeeds; >32,767 raises ValueError
        near_max_segments = "\\".join(["seg_" + ("a" * 196) for _ in range(160)])
        near_max_path = "D:\\" + near_max_segments[:32750]
        ok_max = long_paths_and_clixml.win_long_path(near_max_path)
        self.assertLessEqual(len(ok_max), 32767)

        over_max_path = "D:\\" + ("b" * 32770)
        with self.assertRaises(ValueError):
            long_paths_and_clixml.win_long_path(over_max_path)

    def test_encode_powershell_command_and_strip_clixml_variants(self) -> None:
        script = "Get-Volume -DriveLetter 'D' | ConvertTo-Json -Compress"
        b64_suppressed = long_paths_and_clixml.encode_powershell_command(script, suppress_progress=True)
        decoded = base64.b64decode(b64_suppressed).decode("utf-16-le")
        self.assertEqual(decoded, "$ProgressPreference = 'SilentlyContinue'\n" + script)

        b64_raw = long_paths_and_clixml.encode_powershell_command(script, suppress_progress=False)
        self.assertEqual(base64.b64decode(b64_raw).decode("utf-16-le"), script)

        argv = long_paths_and_clixml.build_encoded_powershell_argv(script)
        self.assertEqual(
            argv[:5],
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"],
        )
        self.assertEqual(argv[5], "-EncodedCommand")
        self.assertEqual(argv[6], b64_suppressed)

        # Leading, embedded, multi-Objs, and trailing CLIXML around valid JSON
        noisy = (
            "#< CLIXML\r\n"
            '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
            '<Obj S="progress" RefId="0"><MS><PR N="Record"><AV>Loading Storage CDXML</AV></PR></MS></Obj>'
            "</Objs>\r\n"
            '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
            '<Obj S="progress" RefId="1"><MS><Objs><Obj S="nested"/></Objs></MS></Obj>'
            "</Objs>\r\n"
            '{"ok":true,"fs":"NTFS","drive_letter":"D"}'
            "#< CLIXML\n"
            '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
            '<Obj S="progress" RefId="2"><MS><PR N="Record"><AV>Done</AV></PR></MS></Obj></Objs>\n'
        )
        cleaned = long_paths_and_clixml.strip_powershell_clixml(noisy)
        parsed = json.loads(cleaned)
        self.assertEqual(parsed, {"ok": True, "fs": "NTFS", "drive_letter": "D"})

        plain = '{"ok":true,"message":"no clixml"}'
        self.assertEqual(long_paths_and_clixml.strip_powershell_clixml(plain), plain)


class TestHandheldProfiles(unittest.TestCase):
    def test_all_eight_handheld_profile_classifications(self) -> None:
        cases = [
            # 1. ASUS ROG Ally (RC71L)
            (
                {
                    "manufacturer": "ASUSTeK COMPUTER INC.",
                    "model": "ROG Ally RC71L_RC71L",
                    "baseboard_product": "RC71L",
                    "bios_version": "RC71L.341",
                    "gpu_name": "AMD Radeon Graphics",
                    "total_ram_bytes": 16 * (1024**3),
                },
                "rog_ally_rc71l",
                "ASUS",
                "Armoury Crate SE",
                True,
                False,
                40.0,
            ),
            # 2. ASUS ROG Ally X (RC72LA)
            (
                {
                    "manufacturer": "ASUSTeK COMPUTER INC.",
                    "model": "ROG Ally X RC72LA_RC72LA",
                    "baseboard_product": "RC72LA",
                    "bios_version": "RC72LA.313",
                    "gpu_name": "AMD Radeon Graphics",
                    "total_ram_bytes": 24 * (1024**3),
                },
                "rog_ally_x_rc72la",
                "ASUS",
                "Armoury Crate SE",
                False,
                False,
                80.0,
            ),
            # 3. ASUS ROG Xbox Ally (RC73YA)
            (
                {
                    "manufacturer": "ASUSTeK COMPUTER INC.",
                    "model": "ROG Xbox Ally RC73YA_RC73YA",
                    "baseboard_product": "RC73YA",
                    "bios_version": "RC73YA.302",
                    "gpu_name": "AMD Radeon Graphics",
                    "total_ram_bytes": 16 * (1024**3),
                },
                "rog_xbox_ally_rc73ya",
                "ASUS",
                "Armoury Crate SE",
                False,
                True,
                60.0,
            ),
            # 4. ASUS ROG Xbox Ally X (RC73XA)
            (
                {
                    "manufacturer": "ASUSTeK COMPUTER INC.",
                    "model": "ROG Xbox Ally X RC73XA_RC73XA",
                    "baseboard_product": "RC73XA",
                    "bios_version": "RC73XA.305",
                    "gpu_name": "AMD Radeon 890M Graphics",
                    "total_ram_bytes": 24 * (1024**3),
                },
                "rog_xbox_ally_x_rc73xa",
                "ASUS",
                "Armoury Crate SE",
                False,
                True,
                80.0,
            ),
            # 5. Lenovo Legion Go / Go S
            (
                {
                    "manufacturer": "LENOVO",
                    "model": "83E1",
                    "baseboard_product": "LNVNB161216",
                    "bios_version": "N3CN35WW",
                    "gpu_name": "AMD Radeon Graphics",
                    "total_ram_bytes": 16 * (1024**3),
                    "system_family": "Legion Go 8APU1",
                },
                "lenovo_legion_go",
                "Lenovo",
                "Legion Space",
                False,
                False,
                49.2,
            ),
            # 6. MSI Claw (Intel Arc GPU)
            (
                {
                    "manufacturer": "Micro-Star International Co., Ltd.",
                    "model": "Claw 8 AI+ A2VM",
                    "baseboard_product": "MS-1T52",
                    "bios_version": "E1T52IMS.109",
                    "gpu_name": "Intel(R) Arc(TM) 140V GPU",
                    "total_ram_bytes": 32 * (1024**3),
                },
                "msi_claw",
                "MSI",
                "MSI Center M",
                False,
                False,
                80.0,
            ),
            # 7. Valve Steam Deck running Windows
            (
                {
                    "manufacturer": "Valve",
                    "model": "Galileo",
                    "baseboard_product": "Galileo",
                    "bios_version": "F7G0112",
                    "gpu_name": "AMD Custom GPU 0932",
                    "total_ram_bytes": 16 * (1024**3),
                },
                "steam_deck_windows",
                "Valve",
                "",
                False,
                False,
                50.0,
            ),
            # 8. Generic Windows 11 Handheld / Gaming PC fallback
            (
                {
                    "manufacturer": "AYANEO",
                    "model": "AYANEO KUN",
                    "baseboard_product": "KUN",
                    "bios_version": "1.05",
                    "gpu_name": "AMD Radeon 780M Graphics",
                    "total_ram_bytes": 32 * (1024**3),
                },
                "generic_windows_handheld",
                "AYANEO",
                "",
                False,
                False,
                None,
            ),
        ]

        seen_families: set[str] = set()
        for kwargs, exp_id, exp_vendor, exp_oem, exp_therm, exp_fse, exp_wh in cases:
            with self.subTest(family_id=exp_id):
                prof = handheld_profiles.classify_handheld_profile(**kwargs)
                seen_families.add(prof.family_id)
                self.assertEqual(prof.family_id, exp_id)
                self.assertEqual(prof.vendor, exp_vendor)
                self.assertEqual(prof.oem_control_app, exp_oem)
                self.assertIs(prof.has_microsd_thermal_advisory, exp_therm)
                self.assertIs(prof.supports_xbox_fse_native, exp_fse)
                self.assertEqual(prof.nominal_battery_wh, exp_wh)
                self.assertEqual(bool(prof.advisories), exp_therm)
                d = prof.to_dict()
                self.assertEqual(d["family_id"], exp_id)
                self.assertIsInstance(d["oem_profile_globs"], list)

                if exp_id == "lenovo_legion_go":
                    self.assertTrue(any("Lenovo\\LegionSpace" in g for g in prof.oem_profile_globs))
                    self.assertTrue(any("%PROGRAMDATA%" in g for g in prof.oem_profile_globs))
                elif exp_id == "msi_claw":
                    self.assertTrue(any("MSI\\MSI Center M" in g for g in prof.oem_profile_globs))
                    self.assertIn("Intel Arc", prof.notes)
                elif exp_id in ("steam_deck_windows", "generic_windows_handheld"):
                    self.assertEqual(prof.oem_profile_globs, ())

        self.assertEqual(seen_families, set(handheld_profiles.ALL_HANDHELD_FAMILY_IDS))

        # Verify Legion Go S (83N0 / 83L3), MSI Claw A1M, Steam Deck Jupiter, and BaseBoard fallback
        go_s = handheld_profiles.classify_handheld_profile("LENOVO", "83L3000AUS")
        self.assertEqual(go_s.family_id, "lenovo_legion_go")
        self.assertIn("Go S", go_s.display_name)

        claw_a1m = handheld_profiles.classify_handheld_profile("MSI", "Claw A1M")
        self.assertEqual(claw_a1m.family_id, "msi_claw")
        self.assertEqual(claw_a1m.nominal_battery_wh, 53.0)

        jupiter = handheld_profiles.classify_handheld_profile("Valve", "Jupiter")
        self.assertEqual(jupiter.family_id, "steam_deck_windows")
        self.assertEqual(jupiter.nominal_battery_wh, 40.0)

        board_fallback = handheld_profiles.classify_handheld_profile(
            "ASUSTeK COMPUTER INC.",
            "System Product Name",
            baseboard_product="RC72LA",
        )
        self.assertEqual(board_fallback.family_id, "rog_ally_x_rc72la")

    def test_detect_handheld_profile_graceful_fallback_and_clixml_stripping(self) -> None:
        class _StubPsTransport:
            mode_name = "remote_ssh"
            target_label = "Stub"

            def __init__(self, rc: int, out: str) -> None:
                self._rc = rc
                self._out = out

            def probe(self) -> dict[str, Any]:
                return {"ok": True}

            def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                _ = (script, timeout)
                return CommandResult(self._rc, self._out, "")

            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                _ = (script, timeout)
                return CommandResult(0, "{}", "")

        # Transport failure -> graceful generic fallback, zero exceptions or false OEM errors
        fallback = handheld_profiles.detect_handheld_profile(_StubPsTransport(1, ""))
        self.assertEqual(fallback.family_id, "generic_windows_handheld")
        self.assertEqual(fallback.oem_control_app, "")

        # CLIXML-wrapped WMI JSON parses cleanly
        clixml_payload = (
            "#< CLIXML\r\n"
            '<Objs Version="1.1.0.1" xmlns="http://schemas.microsoft.com/powershell/2004/04">'
            '<Obj S="progress"><MS/></Obj></Objs>\r\n'
            '{"manufacturer":"ASUSTeK COMPUTER INC.","model":"ROG Xbox Ally X RC73XA",'
            '"baseboard_product":"RC73XA","bios_version":"RC73XA.305",'
            '"gpu_name":"AMD Radeon 890M","total_ram_bytes":25769803776}'
        )
        rc73xa = handheld_profiles.detect_handheld_profile(_StubPsTransport(0, clixml_payload))
        self.assertEqual(rc73xa.family_id, "rog_xbox_ally_x_rc73xa")
        self.assertTrue(rc73xa.supports_xbox_fse_native)
        self.assertEqual(rc73xa.nominal_battery_wh, 80.0)


class TestSdFormatterV2Hardening(unittest.TestCase):
    def test_xbox_fse_smart_process_filter_and_always_blocked_processes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c_dir = root / "C"
            d_dir = root / "D"
            c_dir.mkdir()
            d_dir.mkdir()
            (d_dir / "Emulation").mkdir()
            (d_dir / "Emulation" / "rom.gba").write_bytes(b"GBA")
            overrides = {"C": str(c_dir), "D": str(d_dir)}

            # 1. XboxPcApp & XboxApp running from C: on exFAT without XboxGames/WindowsApps -> ALLOWED!
            tx_fse_ok = _SimulatedSdTransport(
                preflight_payload=_make_sd_preflight(
                    d_fs="exFAT",
                    processes=[
                        {
                            "name": "XboxPcApp",
                            "path": "C:\\Program Files\\WindowsApps\\Microsoft.GamingApp\\XboxPcApp.exe",
                        },
                        {"name": "XboxApp", "path": ""},
                        {"name": "explorer", "path": "C:\\Windows\\explorer.exe"},
                    ],
                ),
                drive_roots={"C": c_dir, "D": d_dir},
            )
            prev_ok = sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                tx_fse_ok,
                drive_letter="D",
                dry_run=True,
                drive_root_overrides=overrides,
            )
            self.assertTrue(prev_ok["ok"])

            # 2. XboxPcApp blocked when XboxGames folder exists on D:
            (d_dir / "XboxGames").mkdir()
            try:
                with self.assertRaisesRegex(SafetyViolationError, "XboxPcApp"):
                    sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                        tx_fse_ok,
                        drive_letter="D",
                        dry_run=True,
                        drive_root_overrides=overrides,
                    )
            finally:
                (d_dir / "XboxGames").rmdir()

            # 3. XboxPcApp blocked when source_fs == "NTFS" or has_xbox_dirs=True in _detect_blocking_processes
            self.assertEqual(
                sd_formatter_v2._detect_blocking_processes(
                    [{"name": "XboxPcApp", "path": "C:\\WindowsApps\\XboxPcApp.exe"}],
                    "D",
                    source_fs="NTFS",
                ),
                ["XboxPcApp.exe"],
            )

            # 4. XboxPcApp blocked when running from D:\ directly even on exFAT without XboxGames
            tx_fse_on_card = _SimulatedSdTransport(
                preflight_payload=_make_sd_preflight(
                    d_fs="exFAT",
                    processes=[{"name": "XboxPcApp", "path": "D:\\Tools\\XboxPcApp.exe"}],
                ),
                drive_roots={"C": c_dir, "D": d_dir},
            )
            with self.assertRaisesRegex(SafetyViolationError, "XboxPcApp"):
                sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                    tx_fse_on_card,
                    drive_letter="D",
                    dry_run=True,
                    drive_root_overrides=overrides,
                )

            # 5. Always-blocked launchers/emulators/backup tools (including ludusavi) & card executables
            for always_blocked in (
                {"name": "steam", "path": "C:\\Program Files (x86)\\Steam\\steam.exe"},
                {"name": "es-de", "path": ""},
                {"name": "retroarch", "path": ""},
                {"name": "eden", "path": ""},
                {"name": "ryujinx", "path": ""},
                {"name": "ludusavi", "path": "C:\\Users\\Player\\Tools\\ludusavi.exe"},
                {"name": "game_runner", "path": "D:\\SteamLibrary\\game_runner.exe"},
            ):
                with self.subTest(proc=always_blocked["name"]):
                    tx_blk = _SimulatedSdTransport(
                        preflight_payload=_make_sd_preflight(processes=[always_blocked]),
                        drive_roots={"C": c_dir, "D": d_dir},
                    )
                    with self.assertRaisesRegex(SafetyViolationError, "Close these programs"):
                        sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                            tx_blk,
                            drive_letter="D",
                            dry_run=True,
                            drive_root_overrides=overrides,
                        )

    def test_over_260_char_paths_4mib_chunks_clixml_acl_and_roundtrip_parity(self) -> None:
        # Verify embedded lp() preamble converts >300-char Windows paths when ALLY_FORCE_WIN_LP=1
        probe_script = (
            "import json, os\n"
            + sd_formatter_v2._REMOTE_WIN_LONG_PATH_PREAMBLE
            + "\nlong_p = 'D:\\\\' + '\\\\'.join(['Seg_' + ('x' * 50) for _ in range(6)]) + '\\\\rom.nsp'\n"
            "ext_p = lp(long_p)\n"
            "print(json.dumps({'len': len(ext_p), 'ext': ext_p, 'unlp': unlp(ext_p) == long_p}))\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", "-c", probe_script],
            capture_output=True,
            text=True,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "ALLY_FORCE_WIN_LP": "1"},
            check=True,
        )
        lp_info = json.loads(proc.stdout)
        self.assertGreater(lp_info["len"], 320)
        self.assertTrue(lp_info["ext"].startswith("\\\\?\\D:\\"))
        self.assertTrue(lp_info["unlp"])

        # Verify *S-1-5-11 Authenticated Users Modify ACL grant in _build_format_volume_ps
        fmt_ps = sd_formatter_v2._build_format_volume_ps(
            "D",
            "ALLY_SD",
            {"volume_serial": "1A2B3C4D", "disk_number": 1, "partition_number": 1, "total_bytes": 256 * 1024**3},
        )
        self.assertIn("icacls.exe ($Letter + ':\\') /grant '*S-1-5-11:(OI)(CI)M' | Out-Null", fmt_ps)

        # Full >320-char multi-chunk (5.25 MiB > 4 MiB) backup -> format -> restore -> parity roundtrip with CLIXML noise
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c_dir = root / "c_nvme"
            d_dir = root / "d_microsd"
            c_dir.mkdir()
            d_dir.mkdir()

            deep_rel_dir = Path(
                "Emulation/storage/eden/sdmc/atmosphere/contents/0100F2C0115B6000/"
                "romfs/Pack/Actor/Weapon_Sword_070_MasterSword_Extended_Directory_Segment_One/"
                "SubArchive_Extended_Directory_Segment_Two_Exceeding_Win32_Max_Path_260"
            )
            long_leaf_name = "Weapon_Sword_070_" + ("ModelMeshPayload_" * 12) + "Bundle.bfres.zs"
            self.assertGreater(len(long_leaf_name), 215)
            self.assertLess(len(long_leaf_name), 250)

            full_deep_dir = d_dir / deep_rel_dir
            full_deep_dir.mkdir(parents=True)
            deep_file = full_deep_dir / long_leaf_name
            self.assertGreater(len(str(deep_file.relative_to(d_dir))), 380)

            # 5.25 MiB payload exercises multi-chunk 4 MiB sequential read/write & SHA-256 verification
            big_payload = (hashlib.sha512(b"ally-sd-4mib-chunk-seed").digest() * 86016)[: 5 * 1024 * 1024 + 262144]
            deep_file.write_bytes(big_payload)

            empty_switch_dir = d_dir / "Emulation" / "roms" / "switch_empty_dlc"
            empty_switch_dir.mkdir(parents=True)
            (d_dir / "System Volume Information").mkdir()
            (d_dir / "System Volume Information" / "IndexerVolumeGuid").write_bytes(b"SYSTEM")

            tx = _SimulatedSdTransport(
                preflight_payload=_make_sd_preflight(
                    user_profile=str(c_dir / "Users" / "Player"),
                    processes=[{"name": "XboxPcApp", "path": "C:\\WindowsApps\\XboxPcApp.exe"}],
                ),
                drive_roots={"C": c_dir, "D": d_dir},
                inject_clixml=True,
            )

            res = sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                tx,
                drive_letter="D",
                dry_run=False,
                confirm_token="FORMAT-D-TO-NTFS",
                new_volume_label="ALLY_NTFS",
                drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["new_fs"], "NTFS")
            self.assertEqual(res["files_migrated"], 1)
            self.assertEqual(res["bytes_migrated"], len(big_payload))
            self.assertEqual(res["empty_dirs_migrated"], 1)
            self.assertTrue(res["staging_cleaned"])
            self.assertEqual(tx.format_calls, 1)
            self.assertIn("D", tx.volume_cache_flushes)
            self.assertEqual(deep_file.read_bytes(), big_payload)
            self.assertTrue(empty_switch_dir.is_dir())
            self.assertFalse((d_dir / "System Volume Information").exists())

    def test_tampering_detection_small_vs_large_volume_threshold_and_hard_blocks(self) -> None:
        # Hard blocks for C: and Disk 0
        tx_block = _SimulatedSdTransport(preflight_payload=_make_sd_preflight(disk_number=0))
        with self.assertRaisesRegex(SafetyViolationError, "system drive"):
            sd_formatter_v2.preview_or_migrate_sd_to_ntfs(tx_block, drive_letter="C:")
        with self.assertRaisesRegex(SafetyViolationError, "Disk 0"):
            sd_formatter_v2.preview_or_migrate_sd_to_ntfs(tx_block, drive_letter="D")
        self.assertEqual(tx_block.format_calls, 0)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c_dir = root / "C"
            d_dir = root / "D"
            c_dir.mkdir()
            d_dir.mkdir()
            save_file = d_dir / "Saves" / "totk.sav"
            save_file.parent.mkdir(parents=True)
            orig_bytes = b"ORIGINAL_SAVE_BYTES_1234567890"
            same_len_tampered = b"TAMPERED_SAVE_BYTES_1234567890"
            self.assertEqual(len(orig_bytes), len(same_len_tampered))
            save_file.write_bytes(orig_bytes)
            overrides = {"C": str(c_dir), "D": str(d_dir)}

            # 1. Same-size source file tampering on small volume (<512 MiB) caught in Pre-format parity with 0 formats!
            tx_src_tamper = _SimulatedSdTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_dir},
            )

            def _tamper_source_in_place(_t_root: str, _s_path: str) -> None:
                save_file.write_bytes(same_len_tampered)

            with self.assertRaisesRegex(SafetyViolationError, "The backup does not match the card"):
                sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                    tx_src_tamper,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="FORMAT-D-TO-NTFS",
                    drive_root_overrides=overrides,
                    pre_format_verify_hook=_tamper_source_in_place,
                )
            self.assertEqual(tx_src_tamper.format_calls, 0)
            stg_root = c_dir / "AllyCompanion" / "sd_staging"
            self.assertEqual(len(list(stg_root.glob("D_to_ntfs_*"))), 1)
            shutil.rmtree(stg_root)

            # Reset source file
            save_file.write_bytes(orig_bytes)

            # 2. When pre_format_full_sha_max_bytes=0 (simulating >=512 MiB card), staging tamper is STILL caught pre-format!
            tx_stg_tamper = _SimulatedSdTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_dir},
            )

            def _tamper_staging_same_size(_t_root: str, s_path: str) -> None:
                (Path(s_path) / "files" / "Saves" / "totk.sav").write_bytes(same_len_tampered)

            with self.assertRaisesRegex(SafetyViolationError, "The backup does not match the card"):
                sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                    tx_stg_tamper,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="FORMAT-D-TO-NTFS",
                    drive_root_overrides=overrides,
                    pre_format_full_sha_max_bytes=0,
                    pre_format_verify_hook=_tamper_staging_same_size,
                )
            self.assertEqual(tx_stg_tamper.format_calls, 0)
            self.assertEqual(len(list(stg_root.glob("D_to_ntfs_*"))), 1)
            shutil.rmtree(stg_root)

            # 3. Even with pre_format_full_sha_max_bytes=0 (large >=512 MiB card), Post-restore ALWAYS does 100% full-card SHA-256!
            tx_post_tamper = _SimulatedSdTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_dir},
            )

            def _tamper_restored_same_size(t_root: str, _s_path: str) -> None:
                (Path(t_root) / "Saves" / "totk.sav").write_bytes(same_len_tampered)

            with self.assertRaisesRegex(SafetyViolationError, "The files on the card do not match the backup"):
                sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                    tx_post_tamper,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="FORMAT-D-TO-NTFS",
                    drive_root_overrides=overrides,
                    pre_format_full_sha_max_bytes=0,
                    post_restore_verify_hook=_tamper_restored_same_size,
                )
            preserved = list(stg_root.glob("D_to_ntfs_*"))
            self.assertEqual(len(preserved), 1)
            self.assertEqual((preserved[0] / "files" / "Saves" / "totk.sav").read_bytes(), orig_bytes)

    def test_dynamic_byte_scaled_timeout_calculation(self) -> None:
        gib = 1024**3
        # 68.71 GiB live card size -> 68.71 GiB // 4 MiB/s + 1200s = 17,589 + 1200 = 18,789s (> 3600s default)
        used_68g = int(68.71 * gib)
        eff_68g = sd_formatter_v2.compute_effective_transfer_timeout(3600, used_68g)
        self.assertEqual(eff_68g, (used_68g // (4 * 1024 * 1024)) + 1200)
        self.assertGreater(eff_68g, 18000)

        # Caller override for min_throughput_bytes_per_sec
        eff_custom = sd_formatter_v2.compute_effective_transfer_timeout(
            900,
            64 * gib,
            min_throughput_bytes_per_sec=8 * 1024 * 1024,
        )
        self.assertEqual(eff_custom, (64 * gib) // (8 * 1024 * 1024) + 1200)

        # Small payload respects caller timeout when caller timeout exceeds scaled floor
        self.assertEqual(sd_formatter_v2.compute_effective_transfer_timeout(3600, 10 * 1024 * 1024), 3600)
        self.assertEqual(sd_formatter_v2.compute_effective_transfer_timeout(600, 0), 1200)

    def test_directory_tree_mismatch_and_reserved_ntfs_names_blocked_before_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c_dir = root / "C"
            d_bad = root / "D_bad"
            c_dir.mkdir()
            d_bad.mkdir()
            (d_bad / "AUX.sav").write_bytes(b"RESERVED_DEVICE_NAME")

            tx_res = _SimulatedSdTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_bad},
            )
            with self.assertRaisesRegex(SafetyViolationError, "Windows does not allow this file name"):
                sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                    tx_res,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="FORMAT-D-TO-NTFS",
                    drive_root_overrides={"C": str(c_dir), "D": str(d_bad)},
                )
            self.assertEqual(tx_res.format_calls, 0)

            # Extra unexpected directory appearing before format triggers directory tree parity rejection
            d_tree = root / "D_tree"
            d_tree.mkdir()
            (d_tree / "Roms").mkdir()
            (d_tree / "Roms" / "a.nes").write_bytes(b"NES_DATA")
            tx_tree = _SimulatedSdTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_tree},
            )

            def _inject_untracked_empty_dir(t_root: str, _s_path: str) -> None:
                (Path(t_root) / "UntrackedLateDir").mkdir()

            with self.assertRaisesRegex(SafetyViolationError, "The folders are not the same"):
                sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                    tx_tree,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="FORMAT-D-TO-NTFS",
                    drive_root_overrides={"C": str(c_dir), "D": str(d_tree)},
                    pre_format_verify_hook=_inject_untracked_empty_dir,
                )
            self.assertEqual(tx_tree.format_calls, 0)


class TestPowerShellShimV2EncodedCommandIntegration(unittest.TestCase):
    def test_encoded_command_icacls_sid_write_volumecache_and_e2e_migration(self) -> None:
        shim_path = SHIM_V2_PATH
        self.assertTrue(shim_path.is_file())
        with tempfile.TemporaryDirectory() as tmp:
            sim_root = Path(tmp)
            state_dir = sim_root / "sim_state"
            drives_dir = sim_root / "sim_drives"
            c_drive = drives_dir / "C"
            d_drive = drives_dir / "D"
            (c_drive / "Users" / "player").mkdir(parents=True)
            (d_drive / "Emulation" / "roms" / "gba").mkdir(parents=True)
            rom_payload = b"GBA_SIM_PAYLOAD_" * 512
            (d_drive / "Emulation" / "roms" / "gba" / "golden_sun.gba").write_bytes(rom_payload)
            state_dir.mkdir(parents=True)

            gib = 1024**3
            sim_state = {
                "is_admin": True,
                "username": "player",
                "hostname": "ROG-ALLY-SIM",
                "system_drive": "C",
                "hardware": {
                    "manufacturer": "ASUSTeK COMPUTER INC.",
                    "model": "ROG Ally X RC72LA_RC72LA",
                    "system_family": "ROG Ally",
                    "baseboard_product": "RC72LA",
                    "bios_version": "RC72LA.313",
                    "gpu_name": "AMD Radeon Graphics",
                    "total_ram_bytes": 24 * gib,
                },
                "volumes": {
                    "C": {
                        "fs": "NTFS",
                        "label": "OS",
                        "drive_type": 3,
                        "health_status": "Healthy",
                        "free_bytes": 150 * gib,
                        "total_bytes": 1900 * gib,
                    },
                    "D": {
                        "fs": "exFAT",
                        "label": "ALLY_SD",
                        "drive_type": 2,
                        "health_status": "Healthy",
                        "free_bytes": 290 * gib,
                        "total_bytes": 366 * gib,
                    },
                },
                "disks": [
                    {"Number": 0, "DeviceId": "0", "BusType": "NVMe", "MediaType": "SSD", "IsBoot": True, "IsSystem": True},
                    {"Number": 1, "DeviceId": "1", "BusType": "SCSI", "MediaType": "Unspecified", "IsBoot": False, "IsSystem": False},
                ],
                "partitions": [
                    {"DiskNumber": 0, "PartitionNumber": 3, "DriveLetter": "C", "IsBoot": True, "IsSystem": True},
                    {"DiskNumber": 1, "PartitionNumber": 1, "DriveLetter": "D", "IsBoot": False, "IsSystem": False},
                ],
                "processes": ["System", "sshd", "explorer", "XboxPcApp"],
            }
            state_file = state_dir / "state.json"
            state_file.write_text(json.dumps(sim_state, indent=2), encoding="utf-8")

            sim_env = {
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                "ALLY_SIM_LIB_DIR": str(SIM_LIB_DIR),
                "ALLY_SIM_STATE": str(state_file),
                "ALLY_SIM_LOCK": str(state_dir / "state.lock"),
                "ALLY_SIM_DRIVES": str(drives_dir),
            }

            class _EncodedShimTransport:
                mode_name = "remote_ssh"
                target_label = "Shim Subprocess Handheld"

                def probe(self) -> dict[str, Any]:
                    return {"ok": True}

                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    b64 = long_paths_and_clixml.encode_powershell_command(script, suppress_progress=True)
                    p = subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            str(shim_path),
                            "-NoProfile",
                            "-NonInteractive",
                            "-ExecutionPolicy",
                            "Bypass",
                            "-EncodedCommand",
                            b64,
                        ],
                        capture_output=True,
                        text=True,
                        env=sim_env,
                        timeout=min(timeout, 60),
                        check=False,
                    )
                    return CommandResult(
                        p.returncode,
                        long_paths_and_clixml.strip_powershell_clixml(p.stdout),
                        long_paths_and_clixml.strip_powershell_clixml(p.stderr),
                    )

                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    p = subprocess.run(
                        [sys.executable, "-B", "-X", "utf8", "-u", "-"],
                        input=script,
                        capture_output=True,
                        text=True,
                        env=sim_env,
                        timeout=min(timeout, 60),
                        check=False,
                    )
                    return CommandResult(p.returncode, p.stdout, p.stderr)

            tx_shim = _EncodedShimTransport()

            # 1. detect_handheld_profile over -EncodedCommand against powershell_shim_v2
            detected = handheld_profiles.detect_handheld_profile(tx_shim)
            self.assertEqual(detected.family_id, "rog_ally_x_rc72la")
            self.assertEqual(detected.nominal_battery_wh, 80.0)

            # 2. Full SD migration over -EncodedCommand against powershell_shim_v2 (with XboxPcApp running!)
            migrated = sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                tx_shim,
                drive_letter="D",
                dry_run=False,
                confirm_token="FORMAT-D-TO-NTFS",
                new_volume_label="ALLY_NTFS",
                drive_root_overrides={"C": str(c_drive), "D": str(d_drive)},
            )
            self.assertTrue(migrated["ok"])
            self.assertEqual(migrated["new_fs"], "NTFS")
            self.assertEqual(migrated["files_migrated"], 1)
            self.assertEqual(
                (d_drive / "Emulation" / "roms" / "gba" / "golden_sun.gba").read_bytes(),
                rom_payload,
            )

            updated_state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(updated_state["volumes"]["D"]["fs"], "NTFS")
            self.assertEqual(updated_state["volumes"]["D"]["label"], "ALLY_NTFS")
            self.assertIn("*S-1-5-11:(OI)(CI)M", updated_state["volumes"]["D"].get("ntfs_acls", []))
            self.assertTrue(updated_state["volumes"]["D"].get("cache_flushed"))

            # 2b. Elevated brownfield restore_windows_defaults preserves pre-existing HiberbootEnabled=0 when no hiberboot backup exists
            from ally_companion.features import presets as presets_mod

            updated_state["is_admin"] = True
            updated_state["power_schemes"] = {
                "schemes": {
                    "381b4222-f694-41f0-9685-ff5bb260df2e": {
                        "pbutton_dc": 2,
                        "pbutton_ac": 2,
                        "rtcwake_dc": 2,
                        "rtcwake_ac": 2,
                    }
                }
            }
            updated_state["registry"] = {
                "HKLM": {
                    "SYSTEM": {
                        "CurrentControlSet": {
                            "Control": {
                                "Session Manager": {
                                    "Power": {"HiberbootEnabled": 0}
                                }
                            }
                        }
                    }
                }
            }
            state_file.write_text(json.dumps(updated_state, indent=2), encoding="utf-8")
            (c_drive / "Users" / "player").mkdir(parents=True, exist_ok=True)

            self.assertIn(
                "if ($hasHiberbootBackup)",
                presets_mod.build_preset_powershell_script("restore_windows_defaults"),
            )
            wg_res = presets_mod.apply_preset(tx_shim, "bag_safe_wake_guard", dry_run=False)
            self.assertTrue(wg_res["ok"], wg_res)
            insp_on = presets_mod.inspect_presets(tx_shim)
            self.assertTrue(insp_on["bag_safe_wake_guard_enabled"])
            self.assertTrue(insp_on["current"]["bag_safe_wake_guard_enabled"])
            self.assertFalse(insp_on["fast_startup_enabled"])

            rst_res = presets_mod.apply_preset(tx_shim, "restore_windows_defaults", dry_run=False)
            self.assertTrue(rst_res["ok"], rst_res)
            insp_after = presets_mod.inspect_presets(tx_shim)
            self.assertFalse(insp_after["bag_safe_wake_guard_enabled"])
            self.assertFalse(insp_after["fast_startup_enabled"])

            # 3. Verify collect_overview_snapshot returns zero-extra-round-trip handheld_profile and capabilities
            class _SnapMockTransport:
                mode_name = "remote_ssh"
                target_label = "Mock"
                calls = 0

                def probe(self) -> dict[str, Any]:
                    return {"ok": True}

                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    _ = (script, timeout)
                    raise AssertionError("collect_overview_snapshot must not invoke PowerShell directly")

                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    _ = (script, timeout)
                    self.calls += 1
                    return CommandResult(
                        0,
                        json.dumps({
                            "hardware": {
                                "manufacturer": "Micro-Star International Co., Ltd.",
                                "model": "Claw 8 AI+ A2VM",
                                "system_family": "Claw",
                                "baseboard_product": "MS-1T52",
                                "total_ram_gb": 32.0,
                                "os_caption": "Windows 11 Home",
                                "os_build": "26200",
                            },
                            "environment": {"username": "Player", "user_profile": "C:\\Users\\Player", "volumes": []},
                            "system": {"bios_version": "E1T52IMS.109", "gpu_name": "Intel(R) Arc(TM) 140V GPU"},
                            "presets_current": {"is_admin": True, "fast_startup_enabled": False, "all_schemes_hibernate": True, "has_backup": True},
                            "games": [],
                            "streaming_detected": {"moonlight": True},
                            "capabilities_probe": {"ludusavi_installed": True, "save_vault_exists": True},
                        }),
                        "",
                    )

            snap_tx = _SnapMockTransport()
            snap = collect_overview_snapshot(snap_tx)
            self.assertEqual(snap_tx.calls, 1)
            self.assertEqual(snap["handheld_profile"]["family_id"], "msi_claw")
            self.assertEqual(snap["capabilities"]["capabilities"]["saves"]["state"], "ready")

    def test_msi_claw_7_ai_plus_vs_8_ai_plus_a2vm_and_icacls_post_format_fail_closed(self) -> None:
        claw_7 = handheld_profiles.classify_handheld_profile(
            manufacturer="Micro-Star International Co., Ltd.",
            model="Claw 7 AI+ A2VM",
            system_family="Claw",
            baseboard_product="MS-1T42",
            gpu_name="Intel(R) Arc(TM) 140V GPU",
        )
        self.assertEqual(claw_7.family_id, "msi_claw")
        self.assertEqual(claw_7.display_name, "MSI Claw 7 AI+")
        self.assertEqual(claw_7.nominal_battery_wh, 54.5)

        claw_8 = handheld_profiles.classify_handheld_profile(
            manufacturer="Micro-Star International Co., Ltd.",
            model="Claw 8 AI+ A2VM",
            system_family="Claw",
            baseboard_product="MS-1T52",
            gpu_name="Intel(R) Arc(TM) 140V GPU",
        )
        self.assertEqual(claw_8.family_id, "msi_claw")
        self.assertEqual(claw_8.display_name, "MSI Claw 8 AI+")
        self.assertEqual(claw_8.nominal_battery_wh, 80.0)

        fmt_ps = sd_formatter_v2._build_format_volume_ps(
            "D",
            "ALLY_SD",
            {"volume_serial": "1A2B3C4D", "disk_number": 1, "partition_number": 1, "total_bytes": 256 * 1024**3},
        )
        self.assertIn("icacls.exe ($Letter + ':\\') /grant '*S-1-5-11:(OI)(CI)M' | Out-Null", fmt_ps)
        self.assertIn("if ($LASTEXITCODE -ne 0)", fmt_ps)

        with tempfile.TemporaryDirectory() as tmp_acl:
            root = Path(tmp_acl)
            c_dir = root / "c_nvme"
            d_dir = root / "d_microsd"
            c_dir.mkdir()
            d_dir.mkdir()
            sample_rom = d_dir / "Emulation" / "roms" / "snes" / "chrono.sfc"
            sample_rom.parent.mkdir(parents=True)
            rom_bytes = b"CHRONO_TRIGGER_ROM_PAYLOAD_ACL_TEST"
            sample_rom.write_bytes(rom_bytes)

            preflight = _make_sd_preflight(
                c_free_gib=80.0,
                d_free_gib=255.0,
                d_total_gib=256.0,
                d_fs="exFAT",
                d_label="ALLY_SD",
            )

            class _FailIcaclsAfterFormatTransport(_SimulatedSdTransport):
                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    if "Format-Volume" in script and "icacls.exe" in script:
                        self.ps_calls.append((script, timeout))
                        self.format_calls += 1
                        for child in list(d_dir.iterdir()):
                            if child.is_dir() and not child.is_symlink():
                                shutil.rmtree(child)
                            else:
                                child.unlink()
                        return CommandResult(
                            1,
                            "",
                            "Failed granting Authenticated Users Modify ACL on D:\\ (icacls exit code 5)",
                        )
                    return super().run_powershell(script, timeout=timeout)

            tx_acl = _FailIcaclsAfterFormatTransport(
                preflight_payload=preflight,
                drive_roots={"C": c_dir, "D": d_dir},
            )
            res_acl = sd_formatter_v2.preview_or_migrate_sd_to_ntfs(
                tx_acl,
                drive_letter="D",
                dry_run=False,
                confirm_token="FORMAT-D-TO-NTFS",
                drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
            )
            self.assertFalse(res_acl["ok"])
            self.assertEqual(res_acl["stage_failed"], "format_volume")
            self.assertTrue(res_acl["staging_preserved"])
            self.assertFalse(res_acl["staging_cleaned"])
            self.assertIn("icacls exit code 5", res_acl["error"])

            staged_root = Path(res_acl["staging_path"])
            self.assertTrue((staged_root / "manifest.json").is_file())
            self.assertEqual(
                (staged_root / "files" / "Emulation" / "roms" / "snes" / "chrono.sfc").read_bytes(),
                rom_bytes,
            )


if __name__ == "__main__":
    unittest.main()
