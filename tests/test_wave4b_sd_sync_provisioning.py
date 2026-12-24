"""Adversarial unit tests for Wave 4B modules: sd_formatter, sync, and provisioning."""

from __future__ import annotations

import ast
import atexit
import hashlib
import io
import itertools
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tokenize
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

import ally_companion
from ally_companion import provisioning, sync
from ally_companion.api.handlers import classify_safety_error
from ally_companion.config import CompanionConfig
from ally_companion.features import sd_formatter
from ally_companion.jobs import JobManager
from ally_companion.safety import SafetyViolationError, sha256_file
from ally_companion.transport.base import DEFAULT_TRANSFER_CHUNK_SIZE, CommandResult
from ally_companion.transport.local_windows import _staged_copy_with_sha256

STAGING_DIR = Path(__file__).resolve().parent
ALLY_COMPANION_REPO = Path(ally_companion.__file__).resolve().parents[2]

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
    """Detect Python 3.10/3.11-incompatible backslashes inside f-string {...} expressions."""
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


_LOCK_DIR = tempfile.mkdtemp(prefix="ally_test_lock_")  # the stand-in handheld keeps its lock here, not in a real home folder
atexit.register(shutil.rmtree, _LOCK_DIR, True)


class _SimulatedHandheldTransport:
    """Executes real Python scripts and staged SHA-256 transfers against isolated temp directories."""

    mode_name = "remote_ssh"
    target_label = "Simulated Handheld"

    def __init__(
        self,
        *,
        preflight_payload: dict[str, Any] | None = None,
        drive_roots: dict[str, Path] | None = None,
        fail_format_volume: bool = False,
        format_wrong_fs: str = "",
        corrupt_download_once: bool = False,
        extra_env: dict[str, str] | None = None,
    ) -> None:
        self.preflight_payload = preflight_payload or {}
        self.drive_roots = dict(drive_roots or {})
        self.fail_format_volume = fail_format_volume
        self.format_wrong_fs = format_wrong_fs
        self.corrupt_download_once = corrupt_download_once
        self.extra_env = {"ALLY_COMPANION_DEVICE_LOCK_DIR": _LOCK_DIR, **(extra_env or {})}
        self.ps_calls: list[str] = []
        self.python_calls: list[str] = []
        self.format_calls: int = 0

    def probe(self) -> dict[str, Any]:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        self.ps_calls.append(script)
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
            new_fs = self.format_wrong_fs or "NTFS"
            if isinstance(self.preflight_payload.get("target"), dict):
                self.preflight_payload["target"]["fs"] = new_fs
            out = {
                "ok": new_fs == "NTFS",
                "drive_letter": letter,
                "fs": new_fs,
                "label": label,
                "free_bytes": 256 * 1024**3,
                "total_bytes": 256 * 1024**3,
            }
            return CommandResult(0, json.dumps(out), "")

        if "install_windows_shortcut.ps1" in script:
            return CommandResult(
                0,
                "Created shortcut: C:\\Users\\Player\\Desktop\\Ally Companion.lnk\n"
                "Created shortcut: C:\\Users\\Player\\AppData\\Roaming\\Microsoft\\Windows"
                "\\Start Menu\\Programs\\Ally Companion.lnk\n",
                "",
            )

        return CommandResult(0, json.dumps(self.preflight_payload), "")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.python_calls.append(script)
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
        if self.corrupt_download_once:
            self.corrupt_download_once = False
            dst_p.write_bytes(b"corrupted-payload-bytes")
        return {
            "ok": True,
            "bytes": written,
            "sha256": digest,
            "local_path": str(dst_p),
            "remote_path": str(src_p),
        }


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
    gpt_type: str = "",
    bus_type: str = "SD",
    media_type: str = "",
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
        },
        "processes": list(processes or [{"name": "explorer", "path": "C:\\Windows\\explorer.exe"}]),
    }


def _create_sample_save_zip(zip_path: Path, game_label: str, save_bytes: bytes) -> str:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(save_bytes).hexdigest()
    manifest = {
        "snapshot_id": zip_path.name,
        "kind": "emudeck_zip",
        "created_at": "2026-12-21T12:00:00-06:00",
        "total_games": 1,
        "total_files": 1,
        "total_bytes": len(save_bytes),
        "folders": [
            {
                "label": game_label,
                "folder_key": "emudeck_0",
                "source_path": "D:\\Emulation\\saves",
                "file_count": 1,
                "total_bytes": len(save_bytes),
                "files": [
                    {
                        "rel_path": "gba/poke.sav",
                        "arcname": "emudeck_0/gba/poke.sav",
                        "bytes": len(save_bytes),
                        "sha256": digest,
                    }
                ],
            }
        ],
    }
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("emudeck_0/gba/poke.sav", save_bytes)
        zf.writestr("_ally_snapshot_manifest.json", json.dumps(manifest, indent=2))
    return sha256_file(zip_path).lower()


def _create_sample_native_snapshot(parent_dir: Path, snap_name: str, payload: bytes) -> Path:
    snap_dir = parent_dir / snap_name
    slot_dir = snap_dir / "0_Stardew_Valley" / "Farm_123"
    slot_dir.mkdir(parents=True, exist_ok=True)
    save_fp = slot_dir / "SaveGameInfo"
    save_fp.write_bytes(payload)
    digest = sha256_file(save_fp).lower()
    manifest = {
        "snapshot_id": snap_name,
        "kind": "native_folders",
        "created_at": "2026-12-21T13:00:00-06:00",
        "total_games": 1,
        "total_files": 1,
        "total_bytes": len(payload),
        "folders": [
            {
                "label": "Stardew Valley",
                "folder_key": "0_Stardew_Valley",
                "source_path": "C:\\Users\\Player\\AppData\\Roaming\\StardewValley\\Saves",
                "file_count": 1,
                "total_bytes": len(payload),
                "files": [
                    {
                        "rel_path": "Farm_123/SaveGameInfo",
                        "bytes": len(payload),
                        "sha256": digest,
                    }
                ],
            }
        ],
    }
    (snap_dir / "snapshot_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return snap_dir


class TestWave4bCodeHygieneAndSafety(unittest.TestCase):
    def test_zero_pii_banned_phrases_and_py310_fstring_backslashes(self) -> None:
        py_files = [
            Path(provisioning.__file__).resolve(),
            Path(sd_formatter.__file__).resolve(),
            Path(sync.__file__).resolve(),
            Path(__file__).resolve(),
        ]
        self.assertEqual(len(py_files), 4)
        for path in py_files:
            text = path.read_text(encoding="utf-8")

            low = text.lower()
            for phrase in BANNED_COPY_PHRASES:
                self.assertNotIn(phrase, low, f"Disallowed phrase {phrase!r} found in {path.name}")

            # Verify zero backslashes inside {...} f-string expressions (Python 3.10/3.11 syntax guard)
            fstring_errs = _find_fstring_backslash_expressions(text)
            self.assertEqual(fstring_errs, [], f"Backslash inside f-string expression in {path.name}: {fstring_errs}")

            # Also inspect string literals that embed Python source snippets executed via run_python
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


class TestSdFormatterSafetyAndMigration(unittest.TestCase):
    def test_hard_blocks_c_drive_disk0_boot_efi_pagefile_and_non_admin(self) -> None:
        transport = _SimulatedHandheldTransport(preflight_payload=_make_sd_preflight())

        for c_variant in ("C", "c:", "C:\\"):
            with self.assertRaisesRegex(SafetyViolationError, "system drive"):
                sd_formatter.preview_or_migrate_sd_to_ntfs(transport, drive_letter=c_variant)
        self.assertEqual(len(transport.ps_calls), 0)

        cases = [
            ({"disk_number": 0}, "Disk 0"),
            ({"is_boot": True}, "OS, boot, EFI"),
            ({"is_system": True}, "OS, boot, EFI"),
            ({"is_efi": True}, "OS, boot, EFI"),
            ({"has_pagefile": True}, "OS, boot, EFI"),
            ({"is_os_volume": True}, "OS, boot, EFI"),
            ({"gpt_type": "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}"}, "OS, boot, EFI"),
            ({"is_readonly": True}, "is locked"),
            ({"d_fs": "NTFS"}, "already NTFS"),
            ({"is_admin": False}, "administrator rights"),
        ]
        for overrides, expected_pattern in cases:
            with self.subTest(overrides=overrides):
                tx = _SimulatedHandheldTransport(preflight_payload=_make_sd_preflight(**overrides))
                with self.assertRaisesRegex(SafetyViolationError, expected_pattern):
                    sd_formatter.preview_or_migrate_sd_to_ntfs(tx, drive_letter="D", dry_run=True)
                self.assertEqual(tx.format_calls, 0)

    def test_blocks_launchers_emulators_and_processes_running_from_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d_dir = Path(tmp) / "d_card"
            c_dir = Path(tmp) / "c_os"
            d_dir.mkdir()
            c_dir.mkdir()

            for proc_entry in (
                {"name": "steam", "path": "C:\\Program Files (x86)\\Steam\\steam.exe"},
                {"name": "ES-DE", "path": "C:\\Users\\Player\\EmuDeck\\ES-DE.exe"},
                {"name": "retroarch.exe", "path": ""},
                {"name": "eden", "path": ""},
                {"name": "Ryujinx", "path": ""},
                {"name": "ludusavi", "path": ""},
                {"name": "custom_game", "path": "D:\\Games\\Indie\\custom_game.exe"},
                {"name": "posix_tool", "path": str(d_dir / "tools" / "runner")},
            ):
                with self.subTest(proc=proc_entry["name"]):
                    tx = _SimulatedHandheldTransport(
                        preflight_payload=_make_sd_preflight(
                            processes=[
                                {"name": "explorer", "path": "C:\\Windows\\explorer.exe"},
                                proc_entry,
                            ]
                        ),
                        drive_roots={"C": c_dir, "D": d_dir},
                    )
                    with self.assertRaisesRegex(SafetyViolationError, "Close these programs"):
                        sd_formatter.preview_or_migrate_sd_to_ntfs(
                            tx,
                            drive_letter="D",
                            drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
                        )

            # XboxApp / XboxPcApp allowed on exFAT without XboxGames, blocked when XboxGames exists on D:
            tx_xbox = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(
                    processes=[{"name": "XboxApp", "path": ""}]
                ),
                drive_roots={"C": c_dir, "D": d_dir},
            )
            ok_prev = sd_formatter.preview_or_migrate_sd_to_ntfs(
                tx_xbox,
                drive_letter="D",
                drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
            )
            self.assertTrue(ok_prev["ok"])
            (d_dir / "XboxGames").mkdir()
            try:
                with self.assertRaisesRegex(SafetyViolationError, "Close these programs"):
                    sd_formatter.preview_or_migrate_sd_to_ntfs(
                        tx_xbox,
                        drive_letter="D",
                        drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
                    )
            finally:
                (d_dir / "XboxGames").rmdir()

    def test_staging_space_and_c_os_reserve_blocks_non_empty_card_and_selects_spacious_drive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            c_dir = Path(tmp) / "c_drive"
            d_dir = Path(tmp) / "d_drive"
            e_dir = Path(tmp) / "e_drive"
            c_dir.mkdir()
            d_dir.mkdir()
            e_dir.mkdir()

            # Create 4,096 bytes of real user data plus excluded $RECYCLE.BIN & System Volume Information noise
            (d_dir / "Games").mkdir()
            (d_dir / "Games" / "data.bin").write_bytes(b"A" * 4096)
            (d_dir / "$RECYCLE.BIN").mkdir()
            (d_dir / "$RECYCLE.BIN" / "trash.bin").write_bytes(b"T" * 99999)
            (d_dir / "System Volume Information").mkdir()
            (d_dir / "System Volume Information" / "WPSettings.dat").write_bytes(b"S" * 88888)

            # Case 1: C: has 10 GiB free -> exceeds 5 GiB buffer for 4 KiB used, BUT < 15 GiB OS reserve -> BLOCKED!
            tx_low_os = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(c_free_gib=10.0),
                drive_roots={"C": c_dir, "D": d_dir},
            )
            with self.assertRaisesRegex(SafetyViolationError, "Windows needs at least"):
                sd_formatter.preview_or_migrate_sd_to_ntfs(
                    tx_low_os,
                    drive_letter="D",
                    drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
                )

            # Case 2: External E: has only 3 GiB free (< 4 KiB + 5 GiB buffer) when explicitly requested -> BLOCKED!
            tx_low_ext = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(
                    c_free_gib=25.0,
                    extra_volumes=[
                        {
                            "letter": "E",
                            "fs": "NTFS",
                            "label": "USB",
                            "free_bytes": 3 * 1024**3,
                            "total_bytes": 32 * 1024**3,
                        }
                    ],
                ),
                drive_roots={"C": c_dir, "D": d_dir, "E": e_dir},
            )
            with self.assertRaisesRegex(SafetyViolationError, "not enough free space on E:") as no_space:
                sd_formatter.preview_or_migrate_sd_to_ntfs(
                    tx_low_ext,
                    drive_letter="D",
                    staging_drive_letter="E",
                    drive_root_overrides={"C": str(c_dir), "D": str(d_dir), "E": str(e_dir)},
                )
            # The phone app chooses its message by this code.
            self.assertEqual(classify_safety_error(no_space.exception).code, "INSUFFICIENT_SPACE")

            # Case 3: E: has 300 GiB free while C: has 25 GiB free -> auto-selects E: and excludes system dirs!
            tx_spacious_e = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(
                    c_free_gib=25.0,
                    extra_volumes=[
                        {
                            "letter": "E",
                            "fs": "NTFS",
                            "label": "FAST_USB_SSD",
                            "free_bytes": 300 * 1024**3,
                            "total_bytes": 500 * 1024**3,
                        }
                    ],
                ),
                drive_roots={"C": c_dir, "D": d_dir, "E": e_dir},
            )
            preview = sd_formatter.preview_or_migrate_sd_to_ntfs(
                tx_spacious_e,
                drive_letter="D",
                dry_run=True,
                drive_root_overrides={"C": str(c_dir), "D": str(d_dir), "E": str(e_dir)},
            )
            self.assertTrue(preview["ok"])
            self.assertEqual(preview["used_files"], 1)
            self.assertEqual(preview["used_bytes"], 4096)
            self.assertEqual(preview["staging_drive"], "E")
            self.assertEqual(preview["required_confirm_token"], "FORMAT-D-TO-NTFS")

    def test_confirm_token_required_and_pre_format_parity_mismatch_aborts_before_format(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            c_dir = Path(tmp) / "c_drive"
            d_dir = Path(tmp) / "d_drive"
            c_dir.mkdir()
            (d_dir / "Emulation" / "roms" / "snes").mkdir(parents=True)
            rom_file = d_dir / "Emulation" / "roms" / "snes" / "chrono.sfc"
            rom_bytes = b"SNES-ROM-PAYLOAD-" * 128
            rom_file.write_bytes(rom_bytes)

            tx = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_dir},
            )

            with self.assertRaisesRegex(SafetyViolationError, "FORMAT-D-TO-NTFS"):
                sd_formatter.preview_or_migrate_sd_to_ntfs(
                    tx,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="WRONG-TOKEN",
                    drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
                )
            self.assertEqual(tx.format_calls, 0)

            # Corrupt staged copy right before pre-format parity verification -> MUST abort with 0 Format-Volume calls!
            def _corrupt_staged(_target_root: str, staging_path: str) -> None:
                staged_rom = Path(staging_path) / "files" / "Emulation" / "roms" / "snes" / "chrono.sfc"
                staged_rom.write_bytes(b"TRUNCATED")

            with self.assertRaisesRegex(SafetyViolationError, "The backup does not match the card"):
                sd_formatter.preview_or_migrate_sd_to_ntfs(
                    tx,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="FORMAT-D-TO-NTFS",
                    drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
                    pre_format_verify_hook=_corrupt_staged,
                )
            self.assertEqual(tx.format_calls, 0)
            self.assertEqual(rom_file.read_bytes(), rom_bytes)

    def test_format_volume_failure_preserves_staging_backup_and_returns_its_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            c_dir = Path(tmp) / "c_drive"
            d_dir = Path(tmp) / "d_drive"
            c_dir.mkdir()
            (d_dir / "SteamLibrary" / "steamapps" / "common" / "Celeste").mkdir(parents=True)
            exe_bytes = b"CELESTE-BINARY-1234567890"
            acf_bytes = b'"AppState" { "appid" "504230" }'
            (d_dir / "SteamLibrary" / "steamapps" / "common" / "Celeste" / "Celeste.exe").write_bytes(exe_bytes)
            (d_dir / "SteamLibrary" / "steamapps" / "appmanifest_504230.acf").write_bytes(acf_bytes)

            tx = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_dir},
                fail_format_volume=True,
            )

            out = sd_formatter.preview_or_migrate_sd_to_ntfs(
                tx,
                drive_letter="D",
                dry_run=False,
                confirm_token="FORMAT-D-TO-NTFS",
                drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
            )
            self.assertEqual(tx.format_calls, 1)
            self.assertFalse(out["ok"])
            self.assertEqual(out["stage_failed"], "format_volume")
            self.assertTrue(out["staging_preserved"])
            self.assertFalse(out["staging_cleaned"])

            staging_dir = Path(out["staging_path"])
            self.assertTrue(staging_dir.is_dir())
            self.assertTrue((staging_dir / "manifest.json").is_file())
            staged_exe = staging_dir / "files" / "SteamLibrary" / "steamapps" / "common" / "Celeste" / "Celeste.exe"
            staged_acf = staging_dir / "files" / "SteamLibrary" / "steamapps" / "appmanifest_504230.acf"
            self.assertEqual(staged_exe.read_bytes(), exe_bytes)
            self.assertEqual(staged_acf.read_bytes(), acf_bytes)

    def test_full_exfat_to_ntfs_backup_format_restore_parity_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            c_dir = Path(tmp) / "c_drive"
            d_dir = Path(tmp) / "d_drive"
            c_dir.mkdir()
            (d_dir / "SteamLibrary" / "steamapps" / "common" / "Balatro").mkdir(parents=True)
            (d_dir / "Emulation" / "roms" / "gba").mkdir(parents=True)
            (d_dir / "Emulation" / "roms" / "ps2_empty").mkdir(parents=True)
            (d_dir / "$RECYCLE.BIN").mkdir()

            f1 = d_dir / "SteamLibrary" / "steamapps" / "common" / "Balatro" / "Balatro.exe"
            f2 = d_dir / "Emulation" / "roms" / "gba" / "minish_cap.gba"
            trash = d_dir / "$RECYCLE.BIN" / "deleted.tmp"
            b1 = os.urandom(8192)
            b2 = os.urandom(16384)
            f1.write_bytes(b1)
            f2.write_bytes(b2)
            trash.write_bytes(b"should-not-be-migrated")

            tx = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_dir},
            )

            stages_seen: list[str] = []
            jm = JobManager()

            def _job_fn(reporter: Any) -> dict[str, Any]:
                def _wrapped_progress(ev: dict[str, Any]) -> None:
                    stages_seen.append(str(ev["stage"]))
                    reporter.update(
                        pct=ev["pct"],
                        stage=ev["stage"],
                        message=ev["message"],
                        bytes_done=ev["bytes_done"],
                        bytes_total=ev["bytes_total"],
                    )

                return sd_formatter.preview_or_migrate_sd_to_ntfs(
                    tx,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="FORMAT-D-TO-NTFS",
                    new_volume_label="ALLY_NTFS",
                    progress=_wrapped_progress,
                    drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
                )

            submitted = jm.submit("sd_format_ntfs", _job_fn)
            for _ in range(100):
                rec = jm.get(submitted.job_id)
                if rec and rec.status in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.05)

            final_job = jm.get(submitted.job_id)
            assert final_job is not None
            self.assertEqual(final_job.status, "completed", final_job.error)
            result = final_job.result
            self.assertTrue(result["ok"])
            self.assertEqual(result["previous_fs"], "exFAT")
            self.assertEqual(result["new_fs"], "NTFS")
            self.assertEqual(result["files_migrated"], 2)
            self.assertEqual(result["bytes_migrated"], len(b1) + len(b2))
            self.assertTrue(result["staging_cleaned"])
            self.assertFalse(result["staging_preserved"])
            self.assertFalse(Path(result["staging_path"]).exists())

            self.assertEqual(tx.format_calls, 1)
            self.assertFalse((d_dir / "$RECYCLE.BIN").exists())
            self.assertEqual(f1.read_bytes(), b1)
            self.assertEqual(f2.read_bytes(), b2)
            self.assertTrue((d_dir / "Emulation" / "roms" / "ps2_empty").is_dir())
            # A stage that takes longer than _WATCH_SECONDS is told again, with how far it is.
            self.assertEqual(
                [stage for stage, _ in itertools.groupby(stages_seen)],
                [
                    "preflight",
                    "stage1_backup",
                    "stage1_verify_parity",
                    "stage2_format",
                    "stage3_restore",
                    "stage3_verify_parity",
                    "completed",
                ],
            )

    def test_empty_card_format_and_keep_staging_backup_option(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            c_dir = Path(tmp) / "c_drive"
            d_dir = Path(tmp) / "d_drive"
            c_dir.mkdir()
            (d_dir / "$RECYCLE.BIN").mkdir(parents=True)
            (d_dir / "$RECYCLE.BIN" / "recycle.dat").write_bytes(b"system-only")

            # Empty card (0 user files) succeeds even if C: only has 8 GiB free
            tx_empty = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(c_free_gib=8.0),
                drive_roots={"C": c_dir, "D": d_dir},
            )
            empty_res = sd_formatter.preview_or_migrate_sd_to_ntfs(
                tx_empty,
                drive_letter="D",
                dry_run=False,
                confirm_token="FORMAT-D-TO-NTFS",
                drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
            )
            self.assertTrue(empty_res["ok"])
            self.assertEqual(empty_res["files_migrated"], 0)
            self.assertEqual(empty_res["new_fs"], "NTFS")

            # Non-empty card with keep_staging_backup=True retains verified staging backup on disk
            (d_dir / "Notes").mkdir()
            (d_dir / "Notes" / "readme.txt").write_text("keep backup test", encoding="utf-8")
            tx_keep = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(
                    c_free_gib=80.0,
                    d_fs="exFAT",
                    user_profile=str(c_dir / "Users" / "Player"),
                ),
                drive_roots={"C": c_dir, "D": d_dir},
            )
            keep_res = sd_formatter.preview_or_migrate_sd_to_ntfs(
                tx_keep,
                drive_letter="D",
                dry_run=False,
                confirm_token="FORMAT-D-TO-NTFS",
                keep_staging_backup=True,
                drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
            )
            self.assertTrue(keep_res["ok"])
            self.assertTrue(keep_res["staging_preserved"])
            self.assertFalse(keep_res["staging_cleaned"])
            self.assertTrue((Path(keep_res["staging_path"]) / "manifest.json").is_file())

    def test_realtek_pcie_scsi_unspecified_sd_allowed_while_nvme_and_disk0_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c_dir = root / "C"
            d_dir = root / "D"
            c_dir.mkdir()
            d_dir.mkdir()
            (d_dir / "retro.gba").write_bytes(b"GBA-ROM")
            overrides = {"C": str(c_dir), "D": str(d_dir)}

            for allowed_bus, allowed_media in (("SCSI", "Unspecified"), ("1", "0"), ("SD", "")):
                tx_ok = _SimulatedHandheldTransport(
                    preflight_payload=_make_sd_preflight(
                        disk_number=1,
                        bus_type=allowed_bus,
                        media_type=allowed_media,
                    ),
                    drive_roots={"C": c_dir, "D": d_dir},
                )
                prev = sd_formatter.preview_or_migrate_sd_to_ntfs(
                    tx_ok,
                    drive_letter="D",
                    dry_run=True,
                    drive_root_overrides=overrides,
                )
                self.assertTrue(prev["ok"])
                self.assertEqual(prev["bus_type"], allowed_bus)

            for blocked_bus in ("NVMe", "17", "RAID"):
                tx_nvme = _SimulatedHandheldTransport(
                    preflight_payload=_make_sd_preflight(disk_number=1, bus_type=blocked_bus),
                    drive_roots={"C": c_dir, "D": d_dir},
                )
                with self.assertRaisesRegex(SafetyViolationError, "internal bus type"):
                    sd_formatter.preview_or_migrate_sd_to_ntfs(
                        tx_nvme,
                        drive_letter="D",
                        dry_run=True,
                        drive_root_overrides=overrides,
                    )


    def test_post_restore_parity_mismatch_cancel_guards_external_staging_null_topology_and_empty_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c_dir = root / "c_drive"
            d_dir = root / "d_drive"
            e_dir = root / "e_drive"
            c_dir.mkdir()
            d_dir.mkdir()
            e_dir.mkdir()

            # (1) Fail-closed rejection when preflight returns disk_number=None or bus_type=""
            for bad_meta in ({"disk_number": None}, {"bus_type": ""}):
                bad_payload = _make_sd_preflight()
                bad_payload["target"].update(bad_meta)
                tx_bad = _SimulatedHandheldTransport(
                    preflight_payload=bad_payload,
                    drive_roots={"C": c_dir, "D": d_dir},
                )
                with self.assertRaises(SafetyViolationError):
                    sd_formatter.preview_or_migrate_sd_to_ntfs(
                        tx_bad,
                        drive_letter="D",
                        dry_run=True,
                        drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
                    )
                self.assertEqual(tx_bad.format_calls, 0)

            # (2) External staging drive (E:) succeeds even when C: free space (8 GiB) is below 15 GiB OS reserve
            (d_dir / "Games").mkdir()
            (d_dir / "Games" / "rom.gba").write_bytes(b"GBA_DATA" * 64)
            tx_ext_low_c = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(
                    c_free_gib=8.0,
                    extra_volumes=[
                        {
                            "letter": "E",
                            "fs": "NTFS",
                            "label": "EXT_SSD",
                            "free_bytes": 200 * 1024**3,
                            "total_bytes": 500 * 1024**3,
                        }
                    ],
                ),
                drive_roots={"C": c_dir, "D": d_dir, "E": e_dir},
            )
            ext_prev = sd_formatter.preview_or_migrate_sd_to_ntfs(
                tx_ext_low_c,
                drive_letter="D",
                staging_drive_letter="E",
                dry_run=True,
                drive_root_overrides={"C": str(c_dir), "D": str(d_dir), "E": str(e_dir)},
            )
            self.assertTrue(ext_prev["ok"])
            self.assertEqual(ext_prev["staging_drive"], "E")

            # (3) Stage 3 post-restore parity mismatch MUST preserve staging_path and never delete the backup
            tx_post_corrupt = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_dir},
            )

            def _corrupt_restored_card(target_root: str, _staging_path: str) -> None:
                (Path(target_root) / "Games" / "rom.gba").write_bytes(b"CORRUPTED_AFTER_RESTORE")

            with self.assertRaisesRegex(SafetyViolationError, "The files on the card do not match the backup") as post_err:
                sd_formatter.preview_or_migrate_sd_to_ntfs(
                    tx_post_corrupt,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="FORMAT-D-TO-NTFS",
                    drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
                    post_restore_verify_hook=_corrupt_restored_card,
                )
            preserved_matches = list((c_dir / "AllyCompanion" / "sd_staging").glob("D_to_ntfs_*"))
            self.assertEqual(len(preserved_matches), 1)
            self.assertIn(str(preserved_matches[0]), str(post_err.exception))
            self.assertEqual(
                (preserved_matches[0] / "files" / "Games" / "rom.gba").read_bytes(),
                b"GBA_DATA" * 64,
            )
            shutil.rmtree(preserved_matches[0])

            # (4a) Pre-format cancellation cleans up staging_path and runs 0 Format-Volume calls
            (d_dir / "Games" / "rom.gba").write_bytes(b"GBA_DATA" * 64)
            cancel_ev_pre = threading.Event()
            jm_pre = JobManager()
            from ally_companion.jobs import JobCancelledError, ProgressReporter

            rep_pre = ProgressReporter(jm_pre, "pre_cancel_job", cancel_ev_pre)
            tx_pre_cancel = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_dir},
            )

            def _trigger_cancel_before_format(_t: str, _s: str) -> None:
                cancel_ev_pre.set()

            with self.assertRaises(JobCancelledError):
                sd_formatter.preview_or_migrate_sd_to_ntfs(
                    tx_pre_cancel,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="FORMAT-D-TO-NTFS",
                    progress=rep_pre,
                    drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
                    pre_format_verify_hook=_trigger_cancel_before_format,
                )
            self.assertEqual(tx_pre_cancel.format_calls, 0)
            self.assertEqual(
                list((c_dir / "Users" / "Player" / "AllyCompanion_SD_Migration").glob("D_*")),
                [],
            )

            # (4b) Cooperative cancellation requested during Stage 2 Format-Volume STILL completes Stage 3 restore & parity!
            cancel_ev_post = threading.Event()
            rep_post = ProgressReporter(jm_pre, "post_cancel_job", cancel_ev_post)

            class _CancelDuringFormatTransport(_SimulatedHandheldTransport):
                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    if "Format-Volume" in script:
                        cancel_ev_post.set()
                    return super().run_powershell(script, timeout=timeout)

            tx_post_cancel = _CancelDuringFormatTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_dir},
            )
            completed_despite_late_cancel = sd_formatter.preview_or_migrate_sd_to_ntfs(
                tx_post_cancel,
                drive_letter="D",
                dry_run=False,
                confirm_token="FORMAT-D-TO-NTFS",
                progress=rep_post,
                drive_root_overrides={"C": str(c_dir), "D": str(d_dir)},
            )
            self.assertTrue(completed_despite_late_cancel["ok"])
            self.assertEqual((d_dir / "Games" / "rom.gba").read_bytes(), b"GBA_DATA" * 64)

            # (5) Card with empty directories only (used_files=0, empty_dirs>0) preserves full directory skeleton across format
            d_skel = root / "d_skeleton"
            (d_skel / "Emulation" / "roms" / "switch").mkdir(parents=True)
            (d_skel / "Emulation" / "saves" / "retroarch").mkdir(parents=True)
            tx_skel = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_skel},
            )
            skel_res = sd_formatter.preview_or_migrate_sd_to_ntfs(
                tx_skel,
                drive_letter="D",
                dry_run=False,
                confirm_token="FORMAT-D-TO-NTFS",
                drive_root_overrides={"C": str(c_dir), "D": str(d_skel)},
            )
            self.assertTrue(skel_res["ok"])
            self.assertEqual(tx_skel.format_calls, 1)
            self.assertTrue((d_skel / "Emulation" / "roms" / "switch").is_dir())
            self.assertTrue((d_skel / "Emulation" / "saves" / "retroarch").is_dir())

    def test_unreadable_subdir_LeadingSpace_ntfs_preflight_and_mid_stage1_cleanup(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            c_dir = root / "c_drive"
            (c_dir / "Users" / "Player").mkdir(parents=True)

            # 1. Unreadable subdirectory (os.scandir OSError inside os.walk) MUST fail closed with 0 Format-Volume calls!
            if os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() != 0:
                d_unread = root / "d_unreadable"
                (d_unread / "GoodDir").mkdir(parents=True)
                (d_unread / "GoodDir" / "keep.bin").write_bytes(b"KEEP_ME")
                bad_sub = d_unread / "UnreadableDir"
                bad_sub.mkdir(parents=True)
                (bad_sub / "precious.sav").write_bytes(b"PRECIOUS_SAVE")
                os.chmod(bad_sub, 0o000)
                try:
                    tx_unr = _SimulatedHandheldTransport(
                        preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                        drive_roots={"C": c_dir, "D": d_unread},
                    )
                    with self.assertRaises(SafetyViolationError):
                        sd_formatter.preview_or_migrate_sd_to_ntfs(
                            tx_unr,
                            drive_letter="D",
                            dry_run=False,
                            confirm_token="FORMAT-D-TO-NTFS",
                            drive_root_overrides={"C": str(c_dir), "D": str(d_unread)},
                        )
                    self.assertEqual(tx_unr.format_calls, 0)
                finally:
                    os.chmod(bad_sub, 0o755)
                self.assertEqual((bad_sub / "precious.sav").read_bytes(), b"PRECIOUS_SAVE")

            # 2. NTFS-disallowed filenames on exFAT (reserved device stem CON.txt, trailing dot) rejected in pre-flight BEFORE Format-Volume
            for bad_rel in ("CON.txt", "TrailingDot."):
                d_bad_name = root / f"d_bad_{bad_rel.replace('.', '_')}"
                d_bad_name.mkdir(parents=True)
                if os.name == "nt":
                    sentinel_file = d_bad_name / "keep.bin"
                    sentinel_file.write_bytes(b"EXFAT_LINUX_FILE")

                    class _ExfatIllegalNameSimTx(_SimulatedHandheldTransport):
                        def __init__(self, *a: Any, injected_name: str, **kw: Any) -> None:
                            super().__init__(*a, **kw)
                            self._injected_name = injected_name

                        def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                            walk_hook = (
                                "import os as _os\n"
                                "_orig_walk = _os.walk\n"
                                "_orig_islink = _os.path.islink\n"
                                f"_bad_fn = {json.dumps(self._injected_name)}\n"
                                "def _sim_walk(top, *a, **kw):\n"
                                "    first = True\n"
                                "    for dp, dns, fns in _orig_walk(top, *a, **kw):\n"
                                "        if first:\n"
                                "            first = False\n"
                                "            fns = list(fns) + [_bad_fn]\n"
                                "        yield dp, dns, fns\n"
                                "_os.walk = _sim_walk\n"
                                "_os.path.islink = lambda p: False if str(p).endswith(_bad_fn) else _orig_islink(p)\n"
                            )
                            return super().run_python(walk_hook + script, timeout=timeout)

                    tx_bad: _SimulatedHandheldTransport = _ExfatIllegalNameSimTx(
                        preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                        drive_roots={"C": c_dir, "D": d_bad_name},
                        injected_name=bad_rel,
                    )
                else:
                    sentinel_file = d_bad_name / bad_rel
                    sentinel_file.write_bytes(b"EXFAT_LINUX_FILE")
                    tx_bad = _SimulatedHandheldTransport(
                        preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                        drive_roots={"C": c_dir, "D": d_bad_name},
                    )
                with self.assertRaisesRegex(SafetyViolationError, "NTFS"):
                    sd_formatter.preview_or_migrate_sd_to_ntfs(
                        tx_bad,
                        drive_letter="D",
                        dry_run=False,
                        confirm_token="FORMAT-D-TO-NTFS",
                        drive_root_overrides={"C": str(c_dir), "D": str(d_bad_name)},
                    )
                self.assertEqual(tx_bad.format_calls, 0)
                self.assertTrue(sentinel_file.is_file())

            # 3. Valid Windows leading-space folder and filename migrate cleanly end-to-end
            d_lead = root / "d_leading_space"
            lead_sub = d_lead / " LeadingSpaceFolder"
            lead_sub.mkdir(parents=True)
            (lead_sub / " game.rom").write_bytes(b"LEADING_SPACE_ROM_PAYLOAD")
            tx_lead = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_lead},
            )
            lead_res = sd_formatter.preview_or_migrate_sd_to_ntfs(
                tx_lead,
                drive_letter="D",
                dry_run=False,
                confirm_token="FORMAT-D-TO-NTFS",
                drive_root_overrides={"C": str(c_dir), "D": str(d_lead)},
            )
            self.assertTrue(lead_res["ok"])
            self.assertEqual(tx_lead.format_calls, 1)
            self.assertEqual((lead_sub / " game.rom").read_bytes(), b"LEADING_SPACE_ROM_PAYLOAD")

            # 4. Mid-Stage-1 copy failure cleans up unmanifested partial sd_staging directory when Format-Volume never ran
            d_mid = root / "d_mid_fail"
            (d_mid / "Games").mkdir(parents=True)
            (d_mid / "Games" / "a.bin").write_bytes(b"AAA")
            tx_mid = _SimulatedHandheldTransport(
                preflight_payload=_make_sd_preflight(user_profile=str(c_dir / "Users" / "Player")),
                drive_roots={"C": c_dir, "D": d_mid},
            )
            orig_stage1 = sd_formatter._run_stage1_backup_copy

            def _fail_after_partial_staging(*args: object, **kwargs: object) -> dict:
                stg_p = Path(str(kwargs.get("staging_path") or (args[2] if len(args) > 2 else "")))
                (stg_p / "files" / "Games").mkdir(parents=True, exist_ok=True)
                (stg_p / "files" / "Games" / "partial.tmp").write_bytes(b"PARTIAL_ORPHAN")
                raise SafetyViolationError("Stage 1 backup failed (Simulated mid-copy I/O read fault).")

            with (
                mock.patch.object(sd_formatter, "_run_stage1_backup_copy", side_effect=_fail_after_partial_staging),
                self.assertRaisesRegex(SafetyViolationError, "Simulated mid-copy I/O read fault"),
            ):
                sd_formatter.preview_or_migrate_sd_to_ntfs(
                    tx_mid,
                    drive_letter="D",
                    dry_run=False,
                    confirm_token="FORMAT-D-TO-NTFS",
                    drive_root_overrides={"C": str(c_dir), "D": str(d_mid)},
                )
            _ = orig_stage1
            self.assertEqual(tx_mid.format_calls, 0)
            staging_parent = c_dir / "AllyCompanion" / "sd_staging"
            remaining_staging = list(staging_parent.glob("D_to_ntfs_*")) if staging_parent.is_dir() else []
            self.assertEqual(remaining_staging, [])


class TestBidirectionalSyncAndOfflineCache(unittest.TestCase):
    def test_offline_ally_and_offline_pc_lww_tombstone_merge_and_strict_secret_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pc_cfg_dir = Path(tmp) / "pc_cfg"
            ally_cfg_dir = Path(tmp) / "ally_cfg"
            pc_cfg_dir.mkdir()
            ally_cfg_dir.mkdir()

            pc_cfg = CompanionConfig(
                mode="remote_ssh",
                host="192.168.1.44",
                ssh_user="Player",
                ssh_key="~/.ssh/id_ed25519_ally_companion",
                port=22,
                nexus_api_key="PC-SECRET-NEXUS-KEY-999",
                active_device_id="my-ally-x",
            )
            ally_cfg = CompanionConfig(
                mode="local_handheld",
                host="",
                ssh_user="",
                ssh_key="",
                nexus_api_key="ALLY-LOCAL-NEXUS-KEY-111",
            )

            target_keep = {
                "id": "custom:stardew-modded",
                "name": "Stardew Modded",
                "install_dir": "D:\\Games\\Stardew",
                "adapter": "smapi",
            }
            target_delete = {
                "id": "custom:old-pack",
                "name": "Old Pack",
                "install_dir": "D:\\Games\\OldPack",
                "adapter": "generic",
            }
            for cfg_obj, cdir, is_hh in ((pc_cfg, pc_cfg_dir, False), (ally_cfg, ally_cfg_dir, True)):
                sync.record_local_mutation(
                    cfg_obj,
                    excluded_game_changes={"413150": True, "1091500": True},
                    custom_target_upserts=[target_keep, target_delete],
                    shared_settings_changes={"xbox_remote_play_client": "xbox_app"},
                    activity_action="baseline",
                    activity_summary="Initial baseline",
                    config_directory=cdir,
                    local_handheld=is_hh,
                    now_ms=1000,
                )

            sync.record_local_mutation(
                pc_cfg,
                excluded_game_changes={"413150": True},
                activity_action="pc_old_edit",
                activity_summary="PC older edit on 413150",
                config_directory=pc_cfg_dir,
                local_handheld=False,
                now_ms=1500,
            )

            sync.record_local_mutation(
                ally_cfg,
                excluded_game_changes={"413150": False, "367520": True},
                custom_target_removals=["custom:old-pack"],
                shared_settings_changes={"xbox_remote_play_client": "better_xcloud"},
                activity_action="ally_offline_edit",
                activity_summary="Ally unexcluded 413150 and deleted old-pack",
                config_directory=ally_cfg_dir,
                local_handheld=True,
                now_ms=2000,
            )

            target_new = {
                "id": "custom:balatro-lovely",
                "name": "Balatro Lovely",
                "install_dir": "D:\\Games\\Balatro",
                "adapter": "lovely",
            }
            sync.record_local_mutation(
                pc_cfg,
                custom_target_upserts=[target_new],
                shared_settings_changes={
                    "pc_streaming_host": "192.168.1.10",
                    "data_root": "D:\\AllyCompanion",
                },
                activity_action="pc_new_edit",
                activity_summary="PC added Balatro target and streaming host",
                config_directory=pc_cfg_dir,
                local_handheld=False,
                now_ms=3000,
            )

            pc_state_pre = sync.load_local_sync_state(cfg=pc_cfg, config_directory=pc_cfg_dir, local_handheld=False)
            ally_state_pre = sync.load_local_sync_state(cfg=ally_cfg, config_directory=ally_cfg_dir, local_handheld=True)
            m_ab = sync.merge_sync_states(pc_state_pre, ally_state_pre)
            m_ba = sync.merge_sync_states(ally_state_pre, pc_state_pre)
            self.assertEqual(m_ab["excluded_games"], m_ba["excluded_games"])
            self.assertEqual(m_ab["custom_mod_targets"], m_ba["custom_mod_targets"])
            self.assertEqual(m_ab["shared_settings"], m_ba["shared_settings"])
            self.assertEqual(m_ab["activity_journal"], m_ba["activity_journal"])

            tx = _SimulatedHandheldTransport()
            res = sync.sync_bidirectional_state(
                tx,
                cfg=pc_cfg,
                config_directory=pc_cfg_dir,
                remote_config_dir_override=str(ally_cfg_dir),
            )
            self.assertTrue(res["ok"])
            self.assertEqual(sorted(pc_cfg.excluded_games or []), ["1091500", "367520"])
            self.assertNotIn("413150", pc_cfg.excluded_games or [])

            merged_target_ids = sorted(t["id"] for t in (pc_cfg.custom_mod_targets or []))
            self.assertEqual(merged_target_ids, ["custom:balatro-lovely", "custom:stardew-modded"])
            self.assertEqual(pc_cfg.xbox_remote_play_client, "better_xcloud")
            self.assertEqual(pc_cfg.pc_streaming_host, "192.168.1.10")
            self.assertEqual(pc_cfg.data_root, "D:\\AllyCompanion")

            self.assertEqual(pc_cfg.mode, "remote_ssh")
            self.assertEqual(pc_cfg.host, "192.168.1.44")
            self.assertEqual(pc_cfg.ssh_key, "~/.ssh/id_ed25519_ally_companion")
            self.assertEqual(pc_cfg.nexus_api_key, "PC-SECRET-NEXUS-KEY-999")

            ally_disk_cfg = json.loads((ally_cfg_dir / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(ally_disk_cfg["mode"], "local_handheld")
            self.assertEqual(ally_disk_cfg["host"], "")
            self.assertEqual(ally_disk_cfg["ssh_key"], "")
            self.assertEqual(ally_disk_cfg["nexus_api_key"], "ALLY-LOCAL-NEXUS-KEY-111")
            self.assertEqual(sorted(ally_disk_cfg["excluded_games"]), ["1091500", "367520"])
            self.assertEqual(ally_disk_cfg["xbox_remote_play_client"], "better_xcloud")
            self.assertEqual(ally_disk_cfg["pc_streaming_host"], "192.168.1.10")

            for forbidden_field in ("mode", "ssh_key", "nexus_api_key", "host", "port"):
                with self.assertRaises(SafetyViolationError):
                    sync.record_local_mutation(
                        pc_cfg,
                        shared_settings_changes={forbidden_field: "attempt"},
                        config_directory=pc_cfg_dir,
                    )

    def test_activity_journal_50_entry_dedup_and_offline_cached_snapshot_overlay(self) -> None:
        s1 = sync.empty_sync_state(device_origin="pc_companion")
        s2 = sync.empty_sync_state(device_origin="local_handheld")
        s1["activity_journal"] = [
            {
                "id": f"evt_{i}",
                "timestamp_ms": 1000 + i,
                "origin": "pc_companion",
                "action": "act",
                "summary": f"Entry {i}",
            }
            for i in range(40)
        ]
        s2["activity_journal"] = [
            {
                "id": f"evt_{i}",
                "timestamp_ms": 1000 + i,
                "origin": "local_handheld",
                "action": "act",
                "summary": f"Entry {i}",
            }
            for i in range(25, 65)
        ]
        merged = sync.merge_sync_states(s1, s2)
        self.assertEqual(len(merged["activity_journal"]), 50)
        ids = [e["id"] for e in merged["activity_journal"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(ids[0], "evt_64")
        self.assertEqual(ids[-1], "evt_15")

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "pc_cfg"
            cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.77", active_device_id="ally-main")
            sample_snapshot = {
                "mode": "remote_ssh",
                "hardware": {"friendly_name": "ASUS ROG Ally X (RC72LA)"},
                "games": [
                    {"id": "413150", "name": "Stardew Valley", "store": "steam"},
                    {"id": "367520", "name": "Hollow Knight", "store": "steam"},
                ],
                "excluded": [],
                "mods": {"413150": [{"name": "ContentPatcher", "enabled": True}]},
                "save_snapshots": [{"snapshot_id": "EmuDeckSaves_20261221.zip"}],
                "nexus_api_key": "MUST-BE-STRIPPED",
            }
            cache_file = sync.save_cached_handheld_snapshot(
                sample_snapshot,
                cfg=cfg,
                config_directory=cfg_dir,
            )
            self.assertTrue(cache_file.is_file())
            self.assertNotIn("MUST-BE-STRIPPED", cache_file.read_text(encoding="utf-8"))

            sync.record_local_mutation(
                cfg,
                excluded_game_changes={"367520": True},
                custom_target_upserts=[
                    {
                        "name": "Celeste Everest",
                        "install_dir": "D:\\Games\\Celeste",
                        "adapter": "everest",
                    }
                ],
                config_directory=cfg_dir,
                now_ms=5000,
            )

            loaded = sync.load_cached_handheld_snapshot(cfg=cfg, config_directory=cfg_dir)
            assert loaded is not None
            self.assertTrue(loaded["is_offline_cache"])
            self.assertEqual([g["id"] for g in loaded["games"]], ["413150"])
            self.assertEqual([g["id"] for g in loaded["excluded"]], ["367520"])
            self.assertEqual(len(loaded["synced_custom_mod_targets"]), 1)
            self.assertEqual(loaded["mods"]["413150"][0]["name"], "ContentPatcher")

    def test_bidirectional_sha256_save_snapshot_mirroring_and_corruption_rejection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pc_cfg_dir = root / "pc_cfg"
            remote_saves = root / "handheld_backup" / "Saves"
            remote_saves.mkdir(parents=True)

            cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.50", active_device_id="ally-saves")
            local_saves = sync.synced_device_dir(cfg=cfg, config_directory=pc_cfg_dir) / "Saves"
            local_saves.mkdir(parents=True)

            shared_bytes = b"SHARED-GBA-SAVE-DATA"
            _create_sample_save_zip(remote_saves / "EmuDeckSaves_20261219_080000.zip", "GBA", shared_bytes)
            _create_sample_save_zip(local_saves / "EmuDeckSaves_20261219_080000.zip", "GBA", shared_bytes)

            hh_zip_sha = _create_sample_save_zip(
                remote_saves / "EmuDeckSaves_20261220_100000.zip",
                "SNES",
                b"HANDHELD-ONLY-SNES-SAVE",
            )
            _create_sample_native_snapshot(remote_saves, "NativeFolders_20261220_110000", b"HH-STARDEW-XML")

            pc_zip_sha = _create_sample_save_zip(
                local_saves / "EmuDeckSaves_20261221_090000.zip",
                "NDS",
                b"PC-ONLY-NDS-SAVE",
            )
            _create_sample_native_snapshot(local_saves, "NativeFolders_20261221_093000", b"PC-STARDEW-XML")

            _create_sample_save_zip(remote_saves / "EmuDeckSaves_20261218_000000.zip", "PS1", b"REMOTE-VARIANT")
            _create_sample_save_zip(local_saves / "EmuDeckSaves_20261218_000000.zip", "PS1", b"LOCAL-VARIANT")

            # Small files arrive in batches and larger ones on their own. A damaged copy is refused either way.
            for damage in (
                mock.patch.object(sync, "_SMALL_FILE_BYTES", 0),
                mock.patch.object(sync._SmallFileReader, "read", lambda _self, _path: b"damaged"),
            ):
                bad_tx = _SimulatedHandheldTransport(corrupt_download_once=True)
                with damage, self.assertRaisesRegex(SafetyViolationError, "did not arrive complete"):
                    sync.sync_save_snapshots(
                        bad_tx,
                        cfg=cfg,
                        config_directory=pc_cfg_dir,
                        remote_saves_dir_override=str(remote_saves),
                    )
                self.assertFalse((local_saves / "EmuDeckSaves_20261220_100000.zip").exists())

            good_tx = _SimulatedHandheldTransport()
            mirror_out = sync.sync_save_snapshots(
                good_tx,
                cfg=cfg,
                config_directory=pc_cfg_dir,
                remote_saves_dir_override=str(remote_saves),
            )
            self.assertTrue(mirror_out["ok"])
            self.assertEqual(
                mirror_out["downloaded"],
                ["EmuDeckSaves_20261220_100000.zip", "NativeFolders_20261220_110000"],
            )
            self.assertEqual(
                mirror_out["uploaded"],
                ["EmuDeckSaves_20261221_090000.zip", "NativeFolders_20261221_093000"],
            )
            self.assertEqual(mirror_out["already_synced"], ["EmuDeckSaves_20261219_080000.zip"])
            self.assertEqual(len(mirror_out["conflicts"]), 1)
            self.assertEqual(mirror_out["conflicts"][0]["name"], "EmuDeckSaves_20261218_000000.zip")

            self.assertEqual(
                sha256_file(local_saves / "EmuDeckSaves_20261220_100000.zip").lower(),
                hh_zip_sha,
            )
            self.assertEqual(
                sha256_file(remote_saves / "EmuDeckSaves_20261221_090000.zip").lower(),
                pc_zip_sha,
            )
            self.assertEqual(
                (
                    local_saves
                    / "NativeFolders_20261220_110000"
                    / "0_Stardew_Valley"
                    / "Farm_123"
                    / "SaveGameInfo"
                ).read_bytes(),
                b"HH-STARDEW-XML",
            )
            self.assertEqual(
                (
                    remote_saves
                    / "NativeFolders_20261221_093000"
                    / "0_Stardew_Valley"
                    / "Farm_123"
                    / "SaveGameInfo"
                ).read_bytes(),
                b"PC-STARDEW-XML",
            )

    def test_run_full_companion_sync_and_adversarial_payload_sanitization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pc_cfg_dir = root / "pc_cfg"
            ally_cfg_dir = root / "ally_cfg"
            remote_saves = root / "ally_saves"
            pc_cfg_dir.mkdir()
            ally_cfg_dir.mkdir()
            remote_saves.mkdir()

            # Write adversarial remote sync_state.json attempting to inject secrets and protected paths
            adversarial_remote = {
                "schema_version": 1,
                "mode": "local_handheld",
                "nexus_api_key": "EVIL-KEY",
                "ssh_key": "EVIL-SSH",
                "excluded_games": {"1145360": {"excluded": True, "updated_at": 9000}},
                "custom_mod_targets": {
                    "custom:evil-sys": {
                        "entry": {
                            "id": "custom:evil-sys",
                            "name": "Evil Sys",
                            "install_dir": "C:\\Windows\\System32",
                            "adapter": "generic",
                        },
                        "updated_at": 9000,
                    },
                    "custom:good-game": {
                        "entry": {
                            "id": "custom:good-game",
                            "name": "Good Game",
                            "install_dir": "D:\\Games\\Hades",
                            "adapter": "generic",
                        },
                        "updated_at": 9000,
                    },
                },
                "shared_settings": {
                    "mode": {"value": "local_handheld", "updated_at": 99999},
                    "nexus_api_key": {"value": "EVIL-KEY", "updated_at": 99999},
                    "data_root": {"value": "C:\\Windows", "updated_at": 99999},
                    "xbox_remote_play_client": {"value": "invalid_client", "updated_at": 99999},
                    "pc_streaming_host": {"value": "192.168.1.88", "updated_at": 9000},
                },
                "activity_journal": [],
            }
            (ally_cfg_dir / "sync_state.json").write_text(json.dumps(adversarial_remote), encoding="utf-8")
            _create_sample_save_zip(remote_saves / "EmuDeckSaves_20261221_150000.zip", "GBA", b"HADES-SAVE")

            pc_cfg = CompanionConfig(
                mode="remote_ssh",
                host="192.168.1.60",
                nexus_api_key="PC-SAFE-KEY",
                active_device_id="ally-full",
            )
            tx = _SimulatedHandheldTransport()
            full_out = sync.run_full_companion_sync(
                tx,
                cfg=pc_cfg,
                config_directory=pc_cfg_dir,
                remote_config_dir_override=str(ally_cfg_dir),
                remote_saves_dir_override=str(remote_saves),
                overview_snapshot={"games": [{"id": "1145360", "name": "Hades"}]},
            )
            self.assertTrue(full_out["ok"])
            self.assertEqual(pc_cfg.mode, "remote_ssh")
            self.assertEqual(pc_cfg.nexus_api_key, "PC-SAFE-KEY")
            self.assertEqual(pc_cfg.data_root, "")
            self.assertEqual(pc_cfg.xbox_remote_play_client, "xbox_app")
            self.assertEqual(pc_cfg.pc_streaming_host, "192.168.1.88")
            self.assertEqual([t["id"] for t in (pc_cfg.custom_mod_targets or [])], ["custom:good-game"])
            self.assertEqual(full_out["saves"]["downloaded"], ["EmuDeckSaves_20261221_150000.zip"])
            self.assertTrue(Path(full_out["cached_snapshot_path"]).is_file())


    def test_offline_snapshot_unexclude_case_insensitivity_multi_device_isolation_and_local_space_guard(self) -> None:
        from unittest import mock

        from ally_companion.features.mods.discovery import classify_moddable_games

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "pc_cfg"
            cfg_dir.mkdir()

            cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.40", active_device_id="ally-a")
            cfg.upsert_device(device_id="ally-a", name="Ally A", host="192.168.1.40")
            cfg.upsert_device(device_id="ally-b", name="Ally B", host="192.168.1.41", activate=False)

            # 1. Real classify_moddable_games snapshot where Terraria was user-hidden ("Hidden by your preferences")
            classified = classify_moddable_games(
                [
                    {"id": "105600", "name": "Terraria", "install_dir": r"D:\SteamLibrary\steamapps\common\Terraria"},
                    {"id": "413150", "name": "Stardew Valley", "install_dir": r"C:\Steam\steamapps\common\Stardew Valley"},
                    {"id": "1172470", "name": "Apex Legends", "install_dir": r"C:\Steam\steamapps\common\Apex"},
                ],
                user_excluded=["terraria"],
            )
            sync.save_cached_handheld_snapshot(
                {
                    "games": classified["active"],
                    "excluded": classified["excluded"],
                },
                cfg=cfg,
                config_directory=cfg_dir,
            )

            # Unexclude Terraria offline (case-insensitive) and exclude Stardew Valley offline
            sync.record_local_mutation(
                cfg,
                excluded_game_changes={"TERRARIA": False, "stardew valley": True},
                config_directory=cfg_dir,
            )
            offline_snap = sync.load_cached_handheld_snapshot(cfg=cfg, config_directory=cfg_dir)
            assert offline_snap is not None
            active_names = {g["name"] for g in offline_snap["games"]}
            excluded_by_name = {e["name"]: e for e in offline_snap["excluded"]}
            self.assertIn("Terraria", active_names)
            self.assertNotIn("Terraria", excluded_by_name)
            self.assertIn("Stardew Valley", excluded_by_name)
            self.assertEqual(excluded_by_name["Stardew Valley"]["exclude_reason"], "Hidden by your preferences")
            self.assertTrue(excluded_by_name["Stardew Valley"]["user_excluded"])
            # Anti-cheat game stays locked in excluded
            self.assertIn("Apex Legends", excluded_by_name)

            # 2. Multi-device switching (Ally A -> Ally B): Ally A's cfg.excluded_games and cfg.custom_mod_targets
            # MUST NOT leak into Ally B's existing sync_state.json!
            cfg.excluded_games = ["stardew valley"]
            cfg.custom_mod_targets = [
                {"id": "custom:ally-a-only", "name": "Ally A Only", "install_dir": r"D:\Games\AllyA", "adapter": "generic"}
            ]
            ally_b_remote_dir = root / "ally_b_remote"
            ally_b_remote_dir.mkdir()
            clean_b_state = {
                "schema_version": 1,
                "excluded_games": {},
                "custom_mod_targets": {},
                "shared_settings": {},
                "activity_journal": [],
            }
            b_local_sync = cfg_dir / "synced" / "ally-b"
            b_local_sync.mkdir(parents=True, exist_ok=True)
            (b_local_sync / "sync_state.json").write_text(json.dumps(clean_b_state), encoding="utf-8")
            (ally_b_remote_dir / "sync_state.json").write_text(json.dumps(clean_b_state), encoding="utf-8")

            cfg.select_device("ally-b")
            tx_b = _SimulatedHandheldTransport()
            b_sync_res = sync.sync_bidirectional_state(
                tx_b,
                cfg=cfg,
                config_directory=cfg_dir,
                remote_config_dir_override=str(ally_b_remote_dir),
            )
            self.assertTrue(b_sync_res["ok"])
            self.assertEqual(cfg.excluded_games, [])
            self.assertEqual(cfg.custom_mod_targets, [])

            # 3. sync_save_snapshots enforces local PC disk SpaceCheck before downloading archives
            remote_saves_b = root / "ally_b_saves"
            remote_saves_b.mkdir()
            _create_sample_save_zip(remote_saves_b / "EmuDeckSaves_20261221_220000.zip", "SNES", b"SAVE_PAYLOAD")
            fake_usage = shutil._ntuple_diskusage(100 * 1024**3, 99 * 1024**3, 512 * 1024**2)  # 0.5 GiB free (< 2 GiB buffer)
            with (
                mock.patch("ally_companion.sync.shutil.disk_usage", return_value=fake_usage),
                self.assertRaisesRegex(SafetyViolationError, "Not enough free space on this computer"),
            ):
                sync.sync_save_snapshots(
                    tx_b,
                    cfg=cfg,
                    config_directory=cfg_dir,
                    remote_saves_dir_override=str(remote_saves_b),
                )

            # 4. Case-variant live unexclude ("terraria" -> "Terraria" / "TERRARIA") clears cfg.excluded_games & bidirectional merge
            case_pc_dir = root / "case_pc_cfg"
            case_hh_dir = root / "case_hh_cfg"
            case_pc_dir.mkdir()
            case_hh_dir.mkdir()
            case_pc_cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.91", active_device_id="case-ally")
            case_hh_cfg = CompanionConfig(mode="local_handheld")

            sync.record_local_mutation(
                case_pc_cfg,
                excluded_game_changes={"terraria": True},
                config_directory=case_pc_dir,
                now_ms=1000,
            )
            self.assertEqual(case_pc_cfg.excluded_games, ["terraria"])

            sync.record_local_mutation(
                case_pc_cfg,
                excluded_game_changes={"Terraria": False},
                config_directory=case_pc_dir,
                now_ms=2000,
            )
            self.assertEqual(case_pc_cfg.excluded_games, [])
            live_recheck = classify_moddable_games(
                [{"id": "105600", "name": "Terraria", "install_dir": r"D:\Games\Terraria"}],
                user_excluded=case_pc_cfg.excluded_games,
            )
            self.assertEqual(len(live_recheck["active"]), 1)

            # Handheld had older lowercase exclusion (ts=1500), PC unexcluded uppercase "TERRARIA" at ts=2500 -> merge keeps unexcluded!
            sync.record_local_mutation(
                case_hh_cfg,
                excluded_game_changes={"terraria": True},
                config_directory=case_hh_dir,
                now_ms=1500,
            )
            sync.record_local_mutation(
                case_pc_cfg,
                excluded_game_changes={"TERRARIA": False},
                config_directory=case_pc_dir,
                now_ms=2500,
            )
            case_merge_out = sync.sync_bidirectional_state(
                tx_b,
                cfg=case_pc_cfg,
                config_directory=case_pc_dir,
                remote_config_dir_override=str(case_hh_dir),
            )
            self.assertTrue(case_merge_out["ok"])
            self.assertEqual(case_pc_cfg.excluded_games, [])
            hh_merged_cfg = json.loads((case_hh_dir / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(hh_merged_cfg["excluded_games"], [])

            # 5. Multi-subfolder directory snapshot tree_sig is invariant to os.walk directory enumeration order
            order_pc_dir = root / "order_pc_cfg"
            order_pc_cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.92", active_device_id="order-ally")
            order_local_saves = sync.synced_device_dir(cfg=order_pc_cfg, config_directory=order_pc_dir) / "Saves"
            order_remote_saves = root / "order_remote_saves"
            for base_saves in (order_local_saves, order_remote_saves):
                snap_d = base_saves / "NativeFolders_20261222_010000"
                (snap_d / "1_Stardew" / "SlotB").mkdir(parents=True)
                (snap_d / "0_Cyberpunk" / "SlotA").mkdir(parents=True)
                (snap_d / "1_Stardew" / "SlotB" / "s.txt").write_bytes(b"STARDEW_SAVE")
                (snap_d / "0_Cyberpunk" / "SlotA" / "c.txt").write_bytes(b"CP2077_SAVE")
                (snap_d / "snapshot_manifest.json").write_text('{"files":2}\n', encoding="utf-8")

            real_walk = os.walk

            def _reversed_local_walk(top: Any, *args: Any, **kwargs: Any):
                entries = []
                for dp, dns, fns in real_walk(top, *args, **kwargs):
                    entries.append((dp, list(reversed(dns)), list(reversed(fns))))
                return iter(entries)

            with mock.patch("ally_companion.sync.os.walk", side_effect=_reversed_local_walk):
                local_scan = sync._scan_local_save_items(order_local_saves)
            normal_scan = sync._scan_local_save_items(order_remote_saves)
            self.assertEqual(
                local_scan["NativeFolders_20261222_010000"]["sha256"],
                normal_scan["NativeFolders_20261222_010000"]["sha256"],
            )

            order_sync = sync.sync_save_snapshots(
                tx_b,
                cfg=order_pc_cfg,
                config_directory=order_pc_dir,
                remote_saves_dir_override=str(order_remote_saves),
            )
            self.assertEqual(order_sync["conflicts"], [])
            self.assertIn("NativeFolders_20261222_010000", order_sync["already_synced"])


class TestHandheldProvisioning(unittest.TestCase):
    def test_build_clean_zip_from_repo_checkout_and_installed_venv_package(self) -> None:
        repo_zip_1 = provisioning.build_clean_handheld_app_zip_bytes(ALLY_COMPANION_REPO)
        repo_zip_2 = provisioning.build_clean_handheld_app_zip_bytes(ALLY_COMPANION_REPO)
        self.assertEqual(hashlib.sha256(repo_zip_1).hexdigest(), hashlib.sha256(repo_zip_2).hexdigest())

        with zipfile.ZipFile(io.BytesIO(repo_zip_1), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("src/ally_companion/__init__.py", names)
            self.assertIn("src/ally_companion/__main__.py", names)
            self.assertIn("launchers/Launch Ally Companion.cmd", names)
            self.assertIn("launchers/install_windows_shortcut.ps1", names)
            self.assertIn("setup/Setup-Handheld-Remote.ps1", names)
            self.assertIn("setup/Undo-Handheld-Remote.ps1", names)
            self.assertIn("setup/Setup-Handheld-Mobile.ps1", names)
            self.assertIn("setup/Undo-Handheld-Mobile.ps1", names)
            for n in names:
                self.assertFalse(n.startswith((".git/", "tests/", "dist/")), f"Leaked {n}")
                self.assertFalse(n.endswith((".pyc", ".enc", ".command", ".sh")), f"Disallowed suffix {n}")

        with tempfile.TemporaryDirectory() as tmp:
            venv_pkg = Path(tmp) / "site-packages" / "ally_companion"
            (venv_pkg / "features").mkdir(parents=True)
            (venv_pkg / "__pycache__").mkdir()
            (venv_pkg / "__init__.py").write_text('__version__ = "0.2.0"\n', encoding="utf-8")
            (venv_pkg / "__main__.py").write_text("def main():\n    return 0\n", encoding="utf-8")
            (venv_pkg / "features" / "demo.py").write_text("VALUE = 1\n", encoding="utf-8")
            (venv_pkg / "__pycache__" / "demo.cpython-312.pyc").write_bytes(b"\x00\x01\x02")
            (venv_pkg / "config.json").write_text('{"nexus_api_key": "DO-NOT-BUNDLE"}', encoding="utf-8")

            venv_zip = provisioning.build_clean_handheld_app_zip_bytes(venv_pkg)
            with zipfile.ZipFile(io.BytesIO(venv_zip), "r") as zf:
                vnames = set(zf.namelist())
                self.assertIn("src/ally_companion/__init__.py", vnames)
                self.assertIn("src/ally_companion/__main__.py", vnames)
                self.assertIn("src/ally_companion/features/demo.py", vnames)
                self.assertIn("launchers/Launch Ally Companion.cmd", vnames)
                self.assertIn("launchers/install_windows_shortcut.ps1", vnames)
                self.assertFalse(any("__pycache__" in n or n.endswith(".pyc") for n in vnames))
                self.assertFalse(any("config.json" in n for n in vnames))

    def test_deploy_and_inspect_handheld_local_app_lifecycle_and_guardrails(self) -> None:
        tx_guard = _SimulatedHandheldTransport()
        with self.assertRaises(SafetyViolationError):
            provisioning.deploy_local_app_to_handheld(
                tx_guard,
                install_dir_override="C:\\Windows\\System32\\AllyCompanion",
            )
        with self.assertRaises(SafetyViolationError):
            provisioning.inspect_handheld_local_app_status(
                tx_guard,
                install_dir_override="/tmp/../escape",
            )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            hh_install = root / "handheld_localappdata" / "AllyCompanion" / "app"
            hh_config = root / "handheld_user" / ".ally-companion"

            pkg_v1 = root / "pkg_v1" / "ally_companion"
            pkg_v1.mkdir(parents=True)
            (pkg_v1 / "__init__.py").write_text('__version__ = "0.1.0"\n', encoding="utf-8")
            (pkg_v1 / "__main__.py").write_text("def main():\n    return 0\n", encoding="utf-8")

            pkg_v2 = root / "pkg_v2" / "ally_companion"
            pkg_v2.mkdir(parents=True)
            (pkg_v2 / "__init__.py").write_text('__version__ = "0.2.0"\n', encoding="utf-8")
            (pkg_v2 / "__main__.py").write_text("def main():\n    return 0\n", encoding="utf-8")
            (pkg_v2 / "extra_feature.py").write_text("ENABLED = True\n", encoding="utf-8")

            tx = _SimulatedHandheldTransport()

            pre_status = provisioning.inspect_handheld_local_app_status(
                tx,
                install_dir_override=str(hh_install),
                config_dir_override=str(hh_config),
                repo_or_pkg_root=pkg_v1,
            )
            self.assertTrue(pre_status["ok"])
            self.assertFalse(pre_status["installed"])
            self.assertFalse(pre_status["up_to_date"])

            dep_v1 = provisioning.deploy_local_app_to_handheld(
                tx,
                create_shortcuts=True,
                install_dir_override=str(hh_install),
                config_dir_override=str(hh_config),
                repo_or_pkg_root=pkg_v1,
            )
            self.assertTrue(dep_v1["ok"])
            self.assertEqual(dep_v1["version"], "0.1.0")
            self.assertEqual(dep_v1["mode"], "local_handheld")
            self.assertTrue(dep_v1["shortcuts_created"])
            self.assertEqual(len(dep_v1["shortcut_paths"]), 2)
            self.assertTrue((hh_install / "installed_version.json").is_file())
            self.assertTrue((hh_install / "launchers" / "Launch Ally Companion.cmd").is_file())

            hh_cfg_file = hh_config / "config.json"
            hh_cfg_data = json.loads(hh_cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(hh_cfg_data["mode"], "local_handheld")
            hh_cfg_data["excluded_games"] = ["413150"]
            hh_cfg_file.write_text(json.dumps(hh_cfg_data, indent=2), encoding="utf-8")

            st_v1 = provisioning.inspect_handheld_local_app_status(
                tx,
                install_dir_override=str(hh_install),
                config_dir_override=str(hh_config),
                repo_or_pkg_root=pkg_v1,
            )
            self.assertTrue(st_v1["installed"])
            self.assertEqual(st_v1["installed_version"], "0.1.0")
            self.assertEqual(st_v1["configured_mode"], "local_handheld")
            self.assertTrue(st_v1["up_to_date"])
            self.assertFalse(st_v1["update_available"])

            st_outdated = provisioning.inspect_handheld_local_app_status(
                tx,
                install_dir_override=str(hh_install),
                config_dir_override=str(hh_config),
                repo_or_pkg_root=pkg_v2,
            )
            self.assertTrue(st_outdated["installed"])
            self.assertFalse(st_outdated["up_to_date"])
            self.assertTrue(st_outdated["update_available"])

            dep_v2 = provisioning.deploy_local_app_to_handheld(
                tx,
                create_shortcuts=False,
                install_dir_override=str(hh_install),
                config_dir_override=str(hh_config),
                repo_or_pkg_root=pkg_v2,
            )
            self.assertTrue(dep_v2["ok"])
            self.assertEqual(dep_v2["version"], "0.2.0")
            self.assertFalse(dep_v2["shortcuts_created"])
            self.assertTrue((hh_install / "src" / "ally_companion" / "extra_feature.py").is_file())

            # A computer that is behind must not put its older version on the handheld, or call it an update.
            st_ahead = provisioning.inspect_handheld_local_app_status(
                tx,
                install_dir_override=str(hh_install),
                config_dir_override=str(hh_config),
                repo_or_pkg_root=pkg_v1,
            )
            self.assertTrue(st_ahead["newer_on_handheld"])
            self.assertFalse(st_ahead["update_available"])
            with self.assertRaisesRegex(SafetyViolationError, "already has version 0.2.0, which is newer"):
                provisioning.deploy_local_app_to_handheld(
                    tx,
                    install_dir_override=str(hh_install),
                    config_dir_override=str(hh_config),
                    repo_or_pkg_root=pkg_v1,
                )
            self.assertTrue((hh_install / "src" / "ally_companion" / "extra_feature.py").is_file())

            after_cfg = json.loads(hh_cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(after_cfg["mode"], "local_handheld")
            self.assertEqual(after_cfg["excluded_games"], ["413150"])

            st_v2 = provisioning.inspect_handheld_local_app_status(
                tx,
                install_dir_override=str(hh_install),
                config_dir_override=str(hh_config),
                repo_or_pkg_root=pkg_v2,
            )
            self.assertTrue(st_v2["up_to_date"])
            self.assertFalse(st_v2["update_available"])


    def test_frozen_pyinstaller_onedir_and_macos_app_bundle_provisioning_parity(self) -> None:
        from unittest import mock

        from ally_companion.pairing_wizard import build_handheld_bootstrap_bundle

        sample_pub = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILM+rvN+TestKeyMaterialOnly0123456789abcdef= player@pc"

        # 1. Simulate frozen PyInstaller --onedir layout (no loose .py in compiled module dir; sources in _MEIPASS)
        with tempfile.TemporaryDirectory() as tmp_pyi:
            meipass = Path(tmp_pyi) / "_internal"
            shutil.copytree(ALLY_COMPANION_REPO / "src" / "ally_companion", meipass / "src" / "ally_companion")
            shutil.copytree(ALLY_COMPANION_REPO / "launchers", meipass / "launchers")
            shutil.copytree(ALLY_COMPANION_REPO / "setup", meipass / "setup")
            shutil.copytree(ALLY_COMPANION_REPO / "docs", meipass / "docs")
            for root_doc in ("pyproject.toml", "README.md", "LICENSE"):
                if (ALLY_COMPANION_REPO / root_doc).is_file():
                    shutil.copy2(ALLY_COMPANION_REPO / root_doc, meipass / root_doc)

            frozen_compiled_dir = Path(tmp_pyi) / "compiled_pyz_only" / "ally_companion"
            frozen_compiled_dir.mkdir(parents=True)
            fake_frozen_init = frozen_compiled_dir / "__init__.pyc"
            fake_frozen_init.write_bytes(b"\x00\x00")

            with (
                mock.patch.object(sys, "_MEIPASS", str(meipass), create=True),
                mock.patch.object(provisioning, "__file__", str(frozen_compiled_dir / "provisioning.pyc")),
            ):
                frozen_app_zip = provisioning.build_clean_handheld_app_zip_bytes()
                frozen_bootstrap = build_handheld_bootstrap_bundle(sample_pub, include_local_app=True)

            with zipfile.ZipFile(io.BytesIO(frozen_app_zip), "r") as zf:
                f_names = set(zf.namelist())
                self.assertIn("src/ally_companion/__init__.py", f_names)
                self.assertIn("src/ally_companion/__main__.py", f_names)
                self.assertIn("launchers/Launch Ally Companion.cmd", f_names)
                self.assertIn("setup/Setup-Handheld-Mobile.ps1", f_names)
                self.assertIn("docs/GETTING_STARTED.md", f_names)

            with zipfile.ZipFile(io.BytesIO(frozen_bootstrap), "r") as bzf:
                b_names = set(bzf.namelist())
                self.assertIn("Setup-Handheld-Remote.ps1", b_names)
                self.assertIn("AllyCompanion-LocalApp.zip", b_names)
                with zipfile.ZipFile(io.BytesIO(bzf.read("AllyCompanion-LocalApp.zip")), "r") as inner_zf:
                    inner_names = set(inner_zf.namelist())
                    self.assertIn("src/ally_companion/__main__.py", inner_names)
                    self.assertIn("launchers/Launch Ally Companion.cmd", inner_names)

        # 2. Build real macOS Ally Companion.app bundle and verify provisioning resolves docs, launchers, setup, and src
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "build_macos_app",
            ALLY_COMPANION_REPO / "packaging" / "build_macos_app.py",
        )
        assert spec is not None and spec.loader is not None
        macos_builder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(macos_builder)

        with tempfile.TemporaryDirectory() as tmp_mac:
            built_info = macos_builder.build_macos_app_bundle(Path(tmp_mac))
            app_res_root = Path(built_info["app_path"]) / "Contents" / "Resources" / "app"
            self.assertTrue((app_res_root / "pyproject.toml").is_file())
            self.assertTrue((app_res_root / "launchers" / "Launch Ally Companion.cmd").is_file())

            mac_zip = provisioning.build_clean_handheld_app_zip_bytes(
                app_res_root / "src" / "ally_companion"
            )
            with zipfile.ZipFile(io.BytesIO(mac_zip), "r") as mzf:
                m_names = set(mzf.namelist())
                self.assertIn("src/ally_companion/__main__.py", m_names)
                self.assertIn("launchers/Launch Ally Companion.cmd", m_names)
                self.assertIn("setup/Setup-Handheld-Remote.ps1", m_names)
                self.assertIn("setup/Setup-Handheld-Mobile.ps1", m_names)
                self.assertIn("docs/GETTING_STARTED.md", m_names)

    def test_round5_provisioning_adversarial_overrides_and_local_handheld_sync_and_lww_guards(self) -> None:
        from unittest import mock

        from ally_companion.transport.local_windows import LocalWindowsTransport

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tx = _SimulatedHandheldTransport()

            bad_overrides = (
                "/",
                "/Users",
                "/ProgramData/ssh",
                "/Windows/System32",
                "/Program Files/ASUS/Armoury Crate SE",
                r"/tmp/a\..\..\Windows",
                "/tmp/app:ads",
            )
            for bad_ov in bad_overrides:
                with self.assertRaises(SafetyViolationError, msg=f"deploy install_dir allowed {bad_ov!r}"):
                    provisioning.deploy_local_app_to_handheld(
                        tx,
                        install_dir_override=bad_ov,
                        repo_or_pkg_root=ALLY_COMPANION_REPO,
                    )
                with self.assertRaises(SafetyViolationError, msg=f"deploy config_dir allowed {bad_ov!r}"):
                    provisioning.deploy_local_app_to_handheld(
                        tx,
                        config_dir_override=bad_ov,
                        repo_or_pkg_root=ALLY_COMPANION_REPO,
                    )
                with self.assertRaises(SafetyViolationError, msg=f"inspect allowed {bad_ov!r}"):
                    provisioning.inspect_handheld_local_app_status(
                        tx,
                        install_dir_override=bad_ov,
                        repo_or_pkg_root=ALLY_COMPANION_REPO,
                    )

            # Remote Windows (os.name == "nt") rejects drive-less '/' overrides even from a POSIX controller
            class _RemoteNtRejectTransport(_SimulatedHandheldTransport):
                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    prefix = "import os, shutil\nos.name = 'nt'\n"
                    return super().run_python(prefix + script, timeout=timeout)

            nt_tx = _RemoteNtRejectTransport()
            posix_dir = re.sub(r"^[A-Za-z]:", "", (root / "AllyApp").as_posix())
            posix_cfg = re.sub(r"^[A-Za-z]:", "", (root / "AllyCfg").as_posix())
            with self.assertRaises(SafetyViolationError):
                provisioning.deploy_local_app_to_handheld(
                    nt_tx,
                    install_dir_override=posix_dir,
                    config_dir_override=posix_cfg,
                    repo_or_pkg_root=ALLY_COMPANION_REPO,
                )
            with self.assertRaises(SafetyViolationError):
                provisioning.inspect_handheld_local_app_status(
                    nt_tx,
                    install_dir_override=posix_dir,
                    config_dir_override=posix_cfg,
                    repo_or_pkg_root=ALLY_COMPANION_REPO,
                )
            self.assertFalse((root / "AllyApp").exists())

            # local_handheld self-sync against LocalWindowsTransport must raise SafetyViolationError
            local_cfg = CompanionConfig(mode="local_handheld")
            local_win_tx = LocalWindowsTransport()
            cfg_dir_sync = root / "self_sync_cfg"
            cfg_dir_sync.mkdir()
            with self.assertRaises(SafetyViolationError):
                sync.sync_bidirectional_state(local_win_tx, cfg=local_cfg, config_directory=cfg_dir_sync)
            with self.assertRaises(SafetyViolationError):
                sync.sync_save_snapshots(local_win_tx, cfg=local_cfg, config_directory=cfg_dir_sync)
            with self.assertRaises(SafetyViolationError):
                sync.run_full_companion_sync(local_win_tx, cfg=local_cfg, config_directory=cfg_dir_sync)

            # Mixed AppID and title keys in excluded_games honor LWW timestamp precedence in load_cached_handheld_snapshot
            lww_cfg_dir = root / "lww_cfg"
            lww_cfg_dir.mkdir()
            lww_cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.55")
            sync.save_cached_handheld_snapshot(
                {
                    "games": [{"id": "413150", "name": "Stardew Valley", "store": "steam"}],
                    "excluded": [],
                },
                cfg=lww_cfg,
                config_directory=lww_cfg_dir,
            )
            sync.record_local_mutation(
                lww_cfg,
                excluded_game_changes={"413150": False},
                config_directory=lww_cfg_dir,
                now_ms=1000,
            )
            sync.record_local_mutation(
                lww_cfg,
                excluded_game_changes={"Stardew Valley": True},
                config_directory=lww_cfg_dir,
                now_ms=2000,
            )
            snap_hidden = sync.load_cached_handheld_snapshot(cfg=lww_cfg, config_directory=lww_cfg_dir)
            assert snap_hidden is not None
            self.assertEqual([g["id"] for g in snap_hidden["games"]], [])
            self.assertEqual([g["id"] for g in snap_hidden["excluded"]], ["413150"])

            # Newer unexclude under AppID beats older exclude under title
            sync.record_local_mutation(
                lww_cfg,
                excluded_game_changes={"413150": False},
                config_directory=lww_cfg_dir,
                now_ms=3000,
            )
            snap_restored = sync.load_cached_handheld_snapshot(cfg=lww_cfg, config_directory=lww_cfg_dir)
            assert snap_restored is not None
            self.assertEqual([g["id"] for g in snap_restored["games"]], ["413150"])
            self.assertEqual([g["id"] for g in snap_restored["excluded"]], [])

            # _scan_remote_save_items skips simulated 0x400 NTFS reparse-point entries
            rem_saves = root / "RemoteSavesReparse"
            rem_saves.mkdir()
            valid_dir = rem_saves / "NativeFolders_20261222_050000"
            (valid_dir / "0_Game").mkdir(parents=True)
            (valid_dir / "0_Game" / "slot.sav").write_bytes(b"VALID")
            (valid_dir / "snapshot_manifest.json").write_text("{}", encoding="utf-8")

            reparse_dir = rem_saves / "NativeFolders_20261222_050001_junction"
            reparse_dir.mkdir()
            (reparse_dir / "snapshot_manifest.json").write_text("{}", encoding="utf-8")
            (reparse_dir / "evil.sav").write_bytes(b"SKIP_ME")

            class _ReparseSaveScanTx(_SimulatedHandheldTransport):
                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    patch_head = (
                        "import os as _os\n"
                        "_orig_lstat = _os.lstat\n"
                        "class _RepSt:\n"
                        "    def __init__(self, st):\n"
                        "        self._st = st\n"
                        "        self.st_file_attributes = 0x400\n"
                        "    def __getattr__(self, k):\n"
                        "        return getattr(self._st, k)\n"
                        f"_target_j = _os.path.normcase(_os.path.abspath({json.dumps(str(reparse_dir))}))\n"
                        "_os.lstat = lambda p, *a, **kw: _RepSt(_orig_lstat(p, *a, **kw)) if _os.path.normcase(_os.path.abspath(str(p).removeprefix('\\\\\\\\?\\\\'))) == _target_j else _orig_lstat(p, *a, **kw)\n"
                    )
                    return super().run_python(patch_head + script, timeout=timeout)

            scanned_items, _, _ = sync._scan_remote_save_items(_ReparseSaveScanTx(), str(rem_saves))
            self.assertIn("NativeFolders_20261222_050000", scanned_items)
            self.assertNotIn("NativeFolders_20261222_050001_junction", scanned_items)
            _ = mock

    def test_phone_companion_enable_on_pc_does_not_leak_opt_in_to_synced_handheld(self) -> None:
        from ally_companion.features import capabilities

        with tempfile.TemporaryDirectory() as tmp_ph:
            root = Path(tmp_ph)
            pc_cfg_dir = root / "pc_cfg"
            handheld_appdata = root / "handheld_appdata"
            pc_cfg_dir.mkdir()
            handheld_appdata.mkdir()

            prev_env = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(pc_cfg_dir)
            try:
                pc_cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.77", ssh_user="Player")
                setup_res = capabilities.run_capability_setup_action(
                    None,
                    pc_cfg,
                    capability_id="phone_companion",
                    action_id="enable_phone_companion",
                )
                self.assertTrue(setup_res["ok"])
                self.assertIs(pc_cfg.mobile_enabled, True)
                self.assertEqual(setup_res["updated_capability"]["state"], "ready")
            finally:
                if prev_env is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_env

            sync.record_local_mutation(
                pc_cfg,
                shared_settings_changes={
                    "enabled_features": ["mods", "phone_companion"],
                    "hidden_features": list(pc_cfg.hidden_features or []),
                },
                config_directory=pc_cfg_dir,
            )

            handheld_cfg_dir = root / "handheld_cfg"
            handheld_cfg_dir.mkdir()
            tx = _SimulatedHandheldTransport()
            sync_res = sync.sync_bidirectional_state(
                tx,
                cfg=pc_cfg,
                config_directory=pc_cfg_dir,
                remote_config_dir_override=str(handheld_cfg_dir),
            )
            self.assertTrue(sync_res["ok"])

            handheld_cfg_raw = json.loads((handheld_cfg_dir / "config.json").read_text(encoding="utf-8"))
            self.assertNotIn("phone_companion", handheld_cfg_raw.get("enabled_features") or [])
            self.assertIsNone(handheld_cfg_raw.get("mobile_enabled"))

            prev_env2 = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(handheld_cfg_dir)
            try:
                handheld_cfg = CompanionConfig(
                    mode="local_handheld",
                    mobile_enabled=handheld_cfg_raw.get("mobile_enabled"),
                    enabled_features=handheld_cfg_raw.get("enabled_features"),
                    hidden_features=handheld_cfg_raw.get("hidden_features"),
                )
                caps = capabilities.inspect_capabilities(None, config=handheld_cfg)
                phone_cap = caps["capabilities"]["phone_companion"]
                self.assertEqual(phone_cap["state"], "needs_setup")
                mob_prereq = next(
                    p for p in phone_cap["prerequisites"] if p["id"] == "mobile_enabled"
                )
                self.assertFalse(mob_prereq["ok"])
            finally:
                if prev_env2 is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_env2

    def test_synced_data_root_persists_across_load_config_when_devices_populated(self) -> None:
        from ally_companion.config import load_config, save_config

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pc_cfg_dir = root / "pc_cfg"
            hh_cfg_dir = root / "hh_cfg"
            pc_cfg_dir.mkdir()
            hh_cfg_dir.mkdir()

            # 1. Populate devices on both PC (post-pairing state with data_root="" plus a second inactive profile) and handheld
            pc_cfg = CompanionConfig(
                mode="remote_ssh",
                nexus_api_key="PC-ONLY-NEXUS-KEY",
            )
            pc_cfg.upsert_device(
                device_id="ally-secondary",
                name="Secondary Handheld",
                mode="remote_ssh",
                host="192.168.1.88",
                ssh_user="player",
                ssh_key=r"C:\Users\Player\.ssh\id_ed25519_ally",
                data_root=r"F:\SecondaryOnlyVault",
                activate=False,
            )
            pc_cfg.upsert_device(
                device_id="ally-main",
                name="ROG Ally X",
                mode="remote_ssh",
                host="192.168.1.77",
                ssh_user="player",
                ssh_key=r"C:\Users\Player\.ssh\id_ed25519_ally",
                data_root="",
                activate=True,
            )

            hh_cfg = CompanionConfig(mode="local_handheld", nexus_api_key="HH-ONLY-NEXUS-KEY")
            hh_cfg.upsert_device(
                device_id="local-ally",
                name="This Handheld",
                mode="local_handheld",
                host="",
                data_root=r"D:\StaleVault",
                activate=True,
            )

            prev_env = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            try:
                os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(pc_cfg_dir)
                save_config(pc_cfg)
                os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(hh_cfg_dir)
                save_config(hh_cfg)

                # 2. Handheld updates shared data_root -> syncs to PC -> both survive save_config + load_config()
                sync.record_local_mutation(
                    hh_cfg,
                    shared_settings_changes={"data_root": r"D:\SharedVault"},
                    config_directory=hh_cfg_dir,
                )
                os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(hh_cfg_dir)
                reloaded_hh_before = load_config()
                self.assertEqual(reloaded_hh_before.data_root, r"D:\SharedVault")

                tx = _SimulatedHandheldTransport()
                os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(pc_cfg_dir)
                sync_res_1 = sync.sync_bidirectional_state(
                    tx,
                    cfg=pc_cfg,
                    config_directory=pc_cfg_dir,
                    remote_config_dir_override=str(hh_cfg_dir),
                )
                self.assertTrue(sync_res_1["ok"])
                save_config(pc_cfg)

                reloaded_pc_1 = load_config()
                self.assertEqual(reloaded_pc_1.data_root, r"D:\SharedVault")
                self.assertEqual(reloaded_pc_1.mode, "remote_ssh")
                self.assertEqual(reloaded_pc_1.host, "192.168.1.77")
                self.assertEqual(reloaded_pc_1.nexus_api_key, "PC-ONLY-NEXUS-KEY")
                assert reloaded_pc_1.devices is not None
                pc_by_id = {d["id"]: d for d in reloaded_pc_1.devices}
                self.assertEqual(pc_by_id["ally-main"]["data_root"], r"D:\SharedVault")
                self.assertEqual(pc_by_id["ally-secondary"]["data_root"], r"F:\SecondaryOnlyVault")

                os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(hh_cfg_dir)
                reloaded_hh_1 = load_config()
                self.assertEqual(reloaded_hh_1.data_root, r"D:\SharedVault")
                self.assertEqual(reloaded_hh_1.mode, "local_handheld")
                self.assertEqual(reloaded_hh_1.nexus_api_key, "HH-ONLY-NEXUS-KEY")
                assert reloaded_hh_1.devices is not None
                hh1_by_id = {d["id"]: d for d in reloaded_hh_1.devices}
                self.assertEqual(hh1_by_id["local-ally"]["data_root"], r"D:\SharedVault")

                # 3. PC updates shared data_root with newer LWW timestamp -> syncs to handheld -> handheld load_config() persists it
                os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(pc_cfg_dir)
                sync.record_local_mutation(
                    reloaded_pc_1,
                    shared_settings_changes={"data_root": r"E:\TravelVault"},
                    config_directory=pc_cfg_dir,
                )
                sync_res_2 = sync.sync_bidirectional_state(
                    tx,
                    cfg=reloaded_pc_1,
                    config_directory=pc_cfg_dir,
                    remote_config_dir_override=str(hh_cfg_dir),
                )
                self.assertTrue(sync_res_2["ok"])
                save_config(reloaded_pc_1)

                reloaded_pc_2 = load_config()
                self.assertEqual(reloaded_pc_2.data_root, r"E:\TravelVault")

                os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(hh_cfg_dir)
                reloaded_hh_2 = load_config()
                self.assertEqual(reloaded_hh_2.data_root, r"E:\TravelVault")
                assert reloaded_hh_2.devices is not None
                hh2_by_id = {d["id"]: d for d in reloaded_hh_2.devices}
                self.assertEqual(hh2_by_id["local-ally"]["data_root"], r"E:\TravelVault")
            finally:
                if prev_env is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_env


if __name__ == "__main__":
    unittest.main()
