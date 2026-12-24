"""Unit tests for fresh single-drive handhelds and brownfield OpenSSH/filesystem/hardlink hardening."""

from __future__ import annotations

import importlib.abc
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
_BASE_REPO_ENV = os.environ.get("ALLY_COMPANION_BASE_REPO", "").strip()
BASE_REPO_ROOT = Path(_BASE_REPO_ENV).resolve() if _BASE_REPO_ENV else REPO_ROOT

if BASE_REPO_ROOT != REPO_ROOT:

    class _StagedOverlayFinder(importlib.abc.MetaPathFinder):
        def __init__(self, overlay_src: Path) -> None:
            self.overlay_src = overlay_src

        def find_spec(
            self,
            fullname: str,
            path: Any = None,
            target: Any = None,
        ) -> importlib.machinery.ModuleSpec | None:
            _ = (path, target)
            if not fullname.startswith("ally_companion."):
                return None
            cand = self.overlay_src.joinpath(*fullname.split(".")).with_suffix(".py")
            if cand.is_file():
                return importlib.util.spec_from_file_location(fullname, cand)
            return None

    sys.meta_path.insert(0, _StagedOverlayFinder(REPO_ROOT / "src"))

if str(BASE_REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(BASE_REPO_ROOT / "src"))

from ally_companion.discovery.hardware import HardwareProfile
from ally_companion.discovery.paths import (
    DiscoveredEnvironment,
    discover_environment,
)
from ally_companion.features.emudeck import (
    audit_emudeck,
    backup_emudeck_saves,
)
from ally_companion.features.mods.discovery import discover_moddable_games
from ally_companion.features.mods.engines import (
    install_mod_archive,
    install_mod_via_transport,
    list_installed_mods,
    list_mod_backups,
    list_mod_profiles,
    remove_or_toggle_mod,
    rollback_mod_backup_via_transport,
    toggle_or_remove_mod_via_transport,
)
from ally_companion.features.saves import (
    check_cloud_save_sync_health,
    list_save_snapshots,
    run_save_backup,
)
from ally_companion.features.snapshot import collect_overview_snapshot
from ally_companion.features.storage import (
    list_installed_games,
    preview_or_move_steam_game,
)
from ally_companion.features.streaming import inspect_streaming_and_emulation
from ally_companion.pairing_wizard import build_handheld_bootstrap_bundle
from ally_companion.safety import restore_rollback_manifest, sha256_file
from ally_companion.transport.base import (
    DEFAULT_TRANSFER_CHUNK_SIZE,
    CommandResult,
)
from ally_companion.transport.local_windows import _staged_copy_with_sha256
from ally_companion.transport.ssh import (
    SshTransport,
    _strip_openssh_pq_warning,
    clear_resolved_python_cache,
    is_host_key_mismatch_output,
)

SAMPLE_PQ_BANNER_LF = (
    "** WARNING: connection is not using a post-quantum key exchange algorithm.\n"
    '** This session may be vulnerable to "store now, decrypt later" attacks.\n'
    "** The server may need to be upgraded. See https://openssh.com/pq.html\n"
)
SAMPLE_PQ_BANNER_CRLF = SAMPLE_PQ_BANNER_LF.replace("\n", "\r\n")

SAMPLE_HOST_KEY_CHANGED = (
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "@    WARNING: REMOTE HOST IDENTIFICATION HAS CHANGED!     @\n"
    "@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@\n"
    "IT IS POSSIBLE THAT SOMEONE IS DOING SOMETHING NASTY!\n"
    "Offending ED25519 key in /Users/example/.ssh/known_hosts:4\n"
    "Host key verification failed.\n"
)

_UNTRUSTED_JUNCTION_PREAMBLE = r"""
import errno as _uj_errno
import os as _uj_os

_orig_listdir = _uj_os.listdir
_orig_scandir = _uj_os.scandir
_orig_stat = _uj_os.stat
_orig_lstat = _uj_os.lstat

def _make_winerror_448(target_p):
    err = PermissionError(_uj_errno.EACCES, "The file cannot be accessed by the system", str(target_p))
    try:
        err.winerror = 448
    except AttributeError:
        pass
    return err

def _should_fault(p, *, on_stat=False):
    s = _uj_os.fsdecode(p) if isinstance(p, (bytes, _uj_os.PathLike)) else str(p)
    norm = s.replace("\\", "/")
    segs = [seg for seg in norm.split("/") if seg]
    if "UntrustedStatFile.bin" in segs and on_stat:
        return True
    if "UntrustedJunction" in segs:
        if on_stat and segs and segs[-1] == "UntrustedJunction":
            return False
        return True
    return False

def _faulting_listdir(p="."):
    if _should_fault(p):
        raise _make_winerror_448(p)
    return _orig_listdir(p)

def _faulting_scandir(p="."):
    if _should_fault(p):
        raise _make_winerror_448(p)
    return _orig_scandir(p)

def _faulting_stat(p, *args, **kwargs):
    if not isinstance(p, int) and _should_fault(p, on_stat=True):
        raise _make_winerror_448(p)
    return _orig_stat(p, *args, **kwargs)

def _faulting_lstat(p, *args, **kwargs):
    if not isinstance(p, int) and _should_fault(p, on_stat=True):
        raise _make_winerror_448(p)
    return _orig_lstat(p, *args, **kwargs)

_uj_os.listdir = _faulting_listdir
_uj_os.scandir = _faulting_scandir
_uj_os.stat = _faulting_stat
_uj_os.lstat = _faulting_lstat
"""


class _SandboxedHandheldTransport:
    """Runs real Python payloads in a subprocess against an isolated temporary directory."""

    mode_name = "remote_ssh"
    target_label = "Sandbox Handheld"

    def __init__(
        self,
        root: Path,
        *,
        volumes: list[dict[str, Any]] | None = None,
        inject_untrusted_junction_faults: bool = False,
        hide_ludusavi: bool = False,
        ps_stdout: str = "",
    ) -> None:
        self.root = root
        self.user_profile = root / "Users" / "Player"
        self.appdata = self.user_profile / "AppData" / "Roaming"
        self.localappdata = self.user_profile / "AppData" / "Local"
        self.programdata = root / "ProgramData"
        for base in (self.user_profile, self.appdata, self.localappdata, self.programdata):
            base.mkdir(parents=True, exist_ok=True)
        self.volumes = (
            list(volumes)
            if volumes is not None
            else [
                {
                    "letter": "C",
                    "root": str(self.root),
                    "fs": "NTFS",
                    "label": "OS",
                    "free_bytes": 400 * 1024**3,
                    "total_bytes": 512 * 1024**3,
                    "drive_type": 3,
                }
            ]
        )
        self.inject_untrusted_junction_faults = inject_untrusted_junction_faults
        self.hide_ludusavi = hide_ludusavi
        self.ps_stdout = ps_stdout

    def probe(self) -> dict[str, Any]:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        _ = timeout
        if "Get-Process" in script:
            return CommandResult(0, self.ps_stdout or "explorer", "")
        return CommandResult(0, self.ps_stdout or "{}", "")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        patched = script
        if "def probe_volumes_fallback():" in patched:
            vols_literal = json.dumps(self.volumes)
            patched = patched.replace("    import winreg", "    winreg = None")
            patched = patched.replace(
                "vols = probe_volumes_fallback()",
                f"vols = json.loads({vols_literal!r})",
            )
            patched = patched.replace(
                r'for c in [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]:',
                "for c in []:",
            )
            patched = patched.replace(
                r'for default_epic in [r"C:\Program Files\Epic Games", r"C:\Program Files (x86)\Epic Games"]:',
                "for default_epic in []:",
            )
            patched = patched.replace(
                r'for default_gog in [r"C:\Program Files (x86)\GOG Galaxy\Games", r"C:\GOG Games"]:',
                "for default_gog in []:",
            )

        preambles: list[str] = []
        if self.hide_ludusavi:
            preambles.append(
                "import shutil as _sh_hide\n"
                "_orig_which = _sh_hide.which\n"
                "_sh_hide.which = lambda cmd, *a, **k: None if 'ludusavi' in str(cmd).lower() else _orig_which(cmd, *a, **k)\n"
            )
        if self.inject_untrusted_junction_faults:
            preambles.append(_UNTRUSTED_JUNCTION_PREAMBLE)

        full_script = ("\n".join(preambles) + "\n" + patched) if preambles else patched
        env = {
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "USERNAME": "Player",
            "USERPROFILE": str(self.user_profile),
            "APPDATA": str(self.appdata),
            "LOCALAPPDATA": str(self.localappdata),
            "ProgramData": str(self.programdata),
            "PUBLIC": str(self.root / "Users" / "Public"),
            "ALLY_COMPANION_EPIC_MANIFESTS": str(self.programdata / "EpicManifests"),
        }
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-u", "-"],
            input=full_script,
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


def _make_zip_bytes(entries: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for arc_name, payload in entries.items():
            zf.writestr(arc_name, payload)
    return buf.getvalue()


class TestFreshAndBrownfieldHandhelds(unittest.TestCase):
    def tearDown(self) -> None:
        clear_resolved_python_cache()

    def test_openssh_pq_warning_stripping_and_host_key_error_preservation(self) -> None:
        self.assertEqual(_strip_openssh_pq_warning(""), "")
        self.assertEqual(_strip_openssh_pq_warning(SAMPLE_PQ_BANNER_LF), "")
        self.assertEqual(_strip_openssh_pq_warning(SAMPLE_PQ_BANNER_CRLF), "")

        # Real authentication failure after PQ KEX banner retains the exact error line
        pq_plus_auth = SAMPLE_PQ_BANNER_LF + "Player@192.168.1.40: Permission denied (publickey).\n"
        self.assertEqual(
            _strip_openssh_pq_warning(pq_plus_auth),
            "Player@192.168.1.40: Permission denied (publickey).\n",
        )

        # Unrelated '**' log lines that are not OpenSSH PQ KEX banners remain untouched
        custom_err = "** Application error: missing archive manifest **\n"
        self.assertEqual(_strip_openssh_pq_warning(custom_err), custom_err)

        # Host-key mismatch warning is 100% preserved whether alone or preceded by PQ banner
        self.assertEqual(_strip_openssh_pq_warning(SAMPLE_HOST_KEY_CHANGED), SAMPLE_HOST_KEY_CHANGED)
        combined_mismatch = SAMPLE_PQ_BANNER_LF + SAMPLE_HOST_KEY_CHANGED
        stripped_mismatch = _strip_openssh_pq_warning(combined_mismatch)
        self.assertIn("REMOTE HOST IDENTIFICATION HAS CHANGED", stripped_mismatch)
        self.assertIn("Host key verification failed.", stripped_mismatch)
        self.assertNotIn("post-quantum", stripped_mismatch.lower())
        self.assertTrue(is_host_key_mismatch_output("", stripped_mismatch))

        # SshTransport.probe(), run_python(), and run_powershell() strip PQ noise end-to-end
        ssh = SshTransport(host="192.168.1.40", ssh_user="Player")
        with mock.patch("ally_companion.transport.ssh.subprocess.run") as mock_run:
            mock_run.return_value = subprocess.CompletedProcess(
                args=["ssh"],
                returncode=255,
                stdout="",
                stderr=pq_plus_auth,
            )
            probe_auth = ssh.probe()
            self.assertFalse(probe_auth["ok"])
            self.assertEqual(probe_auth["error_code"], "not_accepted")
            self.assertEqual(
                probe_auth["detail"],
                "Player@192.168.1.40: Permission denied (publickey).",
            )

            mock_run.return_value = subprocess.CompletedProcess(
                args=["ssh"],
                returncode=255,
                stdout="",
                stderr=combined_mismatch,
            )
            probe_hk = ssh.probe()
            self.assertFalse(probe_hk["ok"])
            self.assertEqual(probe_hk.get("error_code"), "host_key_changed")
            self.assertEqual(probe_hk.get("remediation_command"), "ssh-keygen -R 192.168.1.40")

            mock_run.return_value = subprocess.CompletedProcess(
                args=["ssh"],
                returncode=0,
                stdout='{"ok": true}\n',
                stderr=SAMPLE_PQ_BANNER_CRLF,
            )
            py_res = ssh.run_python("print('ok')")
            self.assertTrue(py_res.ok)
            self.assertEqual(py_res.stderr, "")

            ps_res = ssh.run_powershell("Write-Output '{}'")
            self.assertTrue(ps_res.ok)
            self.assertEqual(ps_res.stderr, "")

    def test_fresh_single_drive_handheld_graceful_zero_error_behavior(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tx = _SandboxedHandheldTransport(root, hide_ludusavi=True)

            env = discover_environment(tx)
            self.assertEqual(env.username, "Player")
            self.assertEqual(env.steam_path, "")
            self.assertEqual(env.steam_libraries, [])
            self.assertEqual(env.xbox_roots, [])
            self.assertEqual(env.epic_roots, [])
            self.assertEqual(env.gog_roots, [])
            self.assertEqual(env.emulation_roots, [])
            self.assertEqual(len(env.volumes), 1)
            self.assertEqual(env.volumes[0]["letter"], "C")
            self.assertEqual(env.backup_root, str(tx.user_profile / "AllyCompanion"))

            inv = list_installed_games(tx)
            self.assertEqual(inv["steam_path"], "")
            self.assertEqual(inv["steam_libraries"], [])
            self.assertEqual(inv["games"], [])
            self.assertEqual(len(inv["volumes"]), 1)

            mod_disc = discover_moddable_games(tx)
            self.assertEqual(mod_disc["active"], [])
            self.assertEqual(mod_disc["excluded"], [])
            self.assertEqual(mod_disc["total_scanned"], 0)

            installed_mods = list_installed_mods(tx, str(root / "NonExistentGame"))
            self.assertFalse(installed_mods["exists"])
            self.assertEqual(installed_mods["mods"], [])

            backups = list_mod_backups(tx)
            self.assertTrue(backups["ok"])
            self.assertEqual(backups["backups"], [])

            profiles = list_mod_profiles(tx)
            self.assertTrue(profiles["ok"])
            self.assertEqual(profiles["profiles"], [])

            save_preview = run_save_backup(tx, dry_run=True)
            self.assertTrue(save_preview["ok"])
            self.assertEqual(save_preview["engine"], "native_folders")
            self.assertIsNone(save_preview["emudeck"])
            self.assertEqual(save_preview["games_summary"]["total_games"], 0)
            self.assertEqual(save_preview["games_summary"]["total_bytes"], 0)

            save_live = run_save_backup(tx, dry_run=False)
            self.assertFalse(save_live["ok"])
            self.assertTrue(save_live["nothing_to_back_up"])
            self.assertEqual(save_live["snapshot_id"], "")
            self.assertEqual(save_live["found"], [])

            snaps = list_save_snapshots(tx)
            self.assertTrue(snaps["ok"])
            self.assertEqual(snaps["snapshots"], [])

            cloud = check_cloud_save_sync_health(tx)
            self.assertTrue(cloud["ok"])
            self.assertTrue(cloud["read_only"])
            self.assertEqual(cloud["steam_cloud"]["pending_count"], 0)
            self.assertTrue(cloud["steam_cloud"]["all_synced"])

            emu_audit = audit_emudeck(tx)
            self.assertTrue(emu_audit["ok"])
            self.assertEqual(emu_audit["emulation_roots"], [])
            self.assertEqual(emu_audit["total_roms"], 0)
            self.assertEqual(emu_audit["rom_counts"], {})
            self.assertEqual(emu_audit["warnings"], [])

            emu_bak = backup_emudeck_saves(tx, dry_run=False)
            self.assertFalse(emu_bak["ok"])
            self.assertTrue(emu_bak["nothing_to_back_up"])
            self.assertEqual(emu_bak["files"], 0)
            self.assertEqual(emu_bak["bytes"], 0)

            stream_info = inspect_streaming_and_emulation(tx)
            self.assertEqual(stream_info["emulation_roots"], [])

            overview = collect_overview_snapshot(tx)
            self.assertEqual(overview["games"], [])
            self.assertEqual(overview["excluded"], [])
            self.assertEqual(overview["environment"]["steam_libraries"], [])

    def test_brownfield_emudeck_junction_oserror_resilience(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            emu_root = root / "Emulation"
            (emu_root / "roms" / "snes").mkdir(parents=True)
            (emu_root / "roms" / "snes" / "ChronoDemo.sfc").write_bytes(b"SNES_ROM_DATA")
            (emu_root / "roms" / "snes" / "UntrustedStatFile.bin").write_bytes(b"FAULT_STAT")
            (emu_root / "roms" / "snes" / "gamelist.xml").write_text(
                '<?xml version="1.0"?><gameList><game><path>./ChronoDemo.sfc</path></game></gameList>',
                encoding="utf-8",
            )
            # Directory simulating WinError 448 ERROR_UNTRUSTED_MOUNT_POINT on elevated NTFS->exFAT junction walk
            (emu_root / "roms" / "UntrustedJunction" / "switch").mkdir(parents=True)
            (emu_root / "roms" / "UntrustedJunction" / "switch" / "Hidden.nsp").write_bytes(b"UNREACHABLE")

            (emu_root / "saves" / "retroarch").mkdir(parents=True)
            (emu_root / "saves" / "retroarch" / "ChronoDemo.srm").write_bytes(b"RETROARCH_SAVE_V1")
            (emu_root / "saves" / "UntrustedJunction").mkdir(parents=True)
            (emu_root / "saves" / "UntrustedJunction" / "blocked.sav").write_bytes(b"BLOCKED")

            tx = _SandboxedHandheldTransport(
                root,
                inject_untrusted_junction_faults=True,
                hide_ludusavi=True,
            )
            # Also seed PC saves and XboxGames containing an untrusted junction sibling
            my_games = tx.user_profile / "Documents" / "My Games"
            (my_games / "Skyrim").mkdir(parents=True)
            (my_games / "Skyrim" / "save1.ess").write_bytes(b"SKYRIM_SAVE_PAYLOAD")
            (my_games / "UntrustedJunction").mkdir(parents=True)
            (my_games / "UntrustedJunction" / "locked.sav").write_bytes(b"LOCKED")

            xbox_dir = root / "XboxGames"
            (xbox_dir / "HaloInfinite").mkdir(parents=True)
            (xbox_dir / "HaloInfinite" / "game.bin").write_bytes(b"XBOX_DATA" * 16)
            (xbox_dir / "HaloInfinite" / "UntrustedJunction").mkdir(parents=True)
            (xbox_dir / "UntrustedJunction").mkdir(parents=True)

            discovered = discover_environment(tx)
            self.assertIn(str(emu_root), discovered.emulation_roots)
            self.assertIn(str(xbox_dir), discovered.xbox_roots)

            audit = audit_emudeck(tx)
            self.assertTrue(audit["ok"])
            self.assertEqual(audit["rom_counts"], {"snes": 1})
            self.assertEqual(audit["total_roms"], 1)
            self.assertEqual(audit["valid_gamelists"], 1)
            self.assertTrue(len(audit["skipped_paths"]) >= 1)

            emu_zip_res = backup_emudeck_saves(tx, dry_run=False)
            # The readable save is kept, but an unreadable folder must never look like a complete backup
            self.assertFalse(emu_zip_res["ok"])
            self.assertTrue(emu_zip_res["partial"])
            self.assertIn("UntrustedJunction", emu_zip_res["error"])
            self.assertEqual(emu_zip_res["files"], 1)
            self.assertTrue(Path(emu_zip_res["zip_path"]).is_file())

            save_res = run_save_backup(tx, dry_run=False, force_native=True)
            self.assertFalse(save_res["ok"])
            self.assertTrue(save_res["partial"])
            self.assertGreaterEqual(len(save_res["skipped_files"]), 2)
            self.assertEqual(len(save_res["found"]), 1)
            self.assertEqual(save_res["found"][0]["files"], 1)
            self.assertIsNotNone(save_res["emudeck"])
            self.assertEqual(save_res["emudeck"]["files"], 1)

            snaps = list_save_snapshots(tx)
            self.assertTrue(snaps["ok"])
            self.assertGreaterEqual(len(snaps["snapshots"]), 2)

            inv = list_installed_games(tx)
            xbox_names = [g["name"] for g in inv["games"] if g["store"] == "xbox"]
            self.assertIn("HaloInfinite", xbox_names)

            mods_out = list_installed_mods(tx, str(my_games / "UntrustedJunction"))
            self.assertFalse(mods_out["exists"])
            self.assertEqual(mods_out["mods"], [])

    def test_ntfs_hardlink_break_on_overwrite_and_remove_preserves_external_vortex_source(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vortex_staging = root / "VortexStaging"
            vortex_staging.mkdir()
            backup_root = root / "AllyCompanion"
            backup_root.mkdir()

            # 1. Local engine overwrite + remove hardlink tests
            local_mods_dir = root / "LocalGame" / "Mods"
            deployed_mod_a = local_mods_dir / "VortexModA"
            deployed_mod_a.mkdir(parents=True)

            vortex_file_a = vortex_staging / "VortexModA_config.json"
            original_v1_bytes = b'{"source":"vortex_staging_v1","preset":"ultra"}'
            vortex_file_a.write_bytes(original_v1_bytes)
            deployed_file_a = deployed_mod_a / "config.json"
            os.link(vortex_file_a, deployed_file_a)
            self.assertEqual(os.stat(vortex_file_a).st_nlink, 2)
            vortex_ino_a = os.stat(vortex_file_a).st_ino

            v2_archive = root / "VortexModA_v2.zip"
            new_v2_bytes = b'{"source":"ally_companion_v2","preset":"handheld"}'
            v2_archive.write_bytes(
                _make_zip_bytes({
                    "VortexModA/manifest.json": b'{"Name":"VortexModA","UniqueID":"Author.VortexModA"}',
                    "VortexModA/config.json": new_v2_bytes,
                })
            )

            local_install_out = install_mod_archive(
                v2_archive,
                game_name="Stardew Valley",
                target_mod_dir=local_mods_dir,
                backup_root=backup_root / "LocalModBackups",
                dry_run=False,
            )
            self.assertTrue(local_install_out["ok"])
            self.assertEqual(local_install_out["hardlinks_broken"], 1)
            self.assertEqual(deployed_file_a.read_bytes(), new_v2_bytes)
            # External Vortex staging file MUST remain 100% unmodified on its original inode!
            self.assertEqual(vortex_file_a.read_bytes(), original_v1_bytes)
            self.assertEqual(os.stat(vortex_file_a).st_ino, vortex_ino_a)
            self.assertEqual(os.stat(vortex_file_a).st_nlink, 1)
            self.assertNotEqual(os.stat(deployed_file_a).st_ino, vortex_ino_a)

            # Rollback manifest restores original v1 content cleanly without re-mutating Vortex staging
            restore_rollback_manifest(Path(local_install_out["backup_manifest"]))
            self.assertEqual(deployed_file_a.read_bytes(), original_v1_bytes)
            self.assertEqual(vortex_file_a.read_bytes(), original_v1_bytes)

            # Local remove with active hardlink
            deployed_mod_b = local_mods_dir / "VortexModB"
            deployed_mod_b.mkdir(parents=True)
            vortex_file_b = vortex_staging / "VortexModB_plugin.dll"
            original_dll_bytes = b"MZ_VORTEX_HARDLINKED_PLUGIN_BINARY"
            vortex_file_b.write_bytes(original_dll_bytes)
            os.link(vortex_file_b, deployed_mod_b / "plugin.dll")
            self.assertEqual(os.stat(vortex_file_b).st_nlink, 2)

            local_rm_out = remove_or_toggle_mod(
                target_mod_dir=local_mods_dir,
                mod_name="VortexModB",
                action="remove",
                backup_root=backup_root / "LocalModBackups",
            )
            self.assertTrue(local_rm_out["ok"])
            self.assertEqual(local_rm_out["hardlinks_broken"], 1)
            self.assertFalse(deployed_mod_b.exists())
            self.assertEqual(vortex_file_b.read_bytes(), original_dll_bytes)
            self.assertEqual(os.stat(vortex_file_b).st_nlink, 1)

            # 2. Transport engine overwrite + remove + rollback hardlink tests
            tx = _SandboxedHandheldTransport(root)
            remote_game_dir = root / "RemoteSteam" / "steamapps" / "common" / "Stardew Valley"
            remote_mod_c = remote_game_dir / "Mods" / "VortexModA"
            remote_mod_c.mkdir(parents=True)
            vortex_file_c = vortex_staging / "RemoteVortex_config.json"
            vortex_file_c.write_bytes(original_v1_bytes)
            remote_deployed_c = remote_mod_c / "config.json"
            os.link(vortex_file_c, remote_deployed_c)
            self.assertEqual(os.stat(vortex_file_c).st_nlink, 2)
            vortex_ino_c = os.stat(vortex_file_c).st_ino

            remote_install_out = install_mod_via_transport(
                tx,
                v2_archive,
                game_id="413150",
                game_name="Stardew Valley",
                install_dir=str(remote_game_dir),
                adapter="smapi",
                dry_run=False,
                preferred_data_root=str(backup_root),
            )
            self.assertTrue(remote_install_out["ok"])
            self.assertEqual(remote_install_out["hardlinks_broken"], 1)
            self.assertTrue(bool(remote_install_out["backup_id"]))
            self.assertEqual(remote_deployed_c.read_bytes(), new_v2_bytes)
            self.assertEqual(vortex_file_c.read_bytes(), original_v1_bytes)
            self.assertEqual(os.stat(vortex_file_c).st_ino, vortex_ino_c)
            self.assertEqual(os.stat(vortex_file_c).st_nlink, 1)

            # Re-hardlink before rollback to verify rollback os.replace also preserves external inode
            remote_deployed_c.unlink()
            vortex_v3 = vortex_staging / "RemoteVortex_v3.json"
            vortex_v3.write_bytes(b'{"source":"vortex_v3"}')
            os.link(vortex_v3, remote_deployed_c)
            rb_out = rollback_mod_backup_via_transport(
                tx,
                backup_id=remote_install_out["backup_id"],
                dry_run=False,
                preferred_data_root=str(backup_root),
            )
            self.assertTrue(rb_out["ok"])
            self.assertEqual(remote_deployed_c.read_bytes(), original_v1_bytes)
            self.assertEqual(vortex_v3.read_bytes(), b'{"source":"vortex_v3"}')

            # Transport remove on hardlinked mod
            remote_deployed_c.unlink()
            os.link(vortex_file_c, remote_deployed_c)
            self.assertEqual(os.stat(vortex_file_c).st_nlink, 2)
            rm_tx_out = toggle_or_remove_mod_via_transport(
                tx,
                game_name="Stardew Valley",
                install_dir=str(remote_game_dir),
                adapter="smapi",
                mod_name="VortexModA",
                action="remove",
                dry_run=False,
                preferred_data_root=str(backup_root),
            )
            self.assertTrue(rm_tx_out["ok"])
            self.assertEqual(rm_tx_out["hardlinks_broken"], 1)
            self.assertFalse(remote_mod_c.exists())
            self.assertEqual(vortex_file_c.read_bytes(), original_v1_bytes)
            self.assertEqual(os.stat(vortex_file_c).st_nlink, 1)

    def test_brownfield_steamlibrary_vdf_preservation_and_dual_ntfs_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            steam_c = root / "SteamC"
            steam_d = root / "DriveD" / "SteamLibrary"
            sa_c = steam_c / "steamapps"
            sa_d = steam_d / "steamapps"
            (sa_c / "common" / "Balatro").mkdir(parents=True)
            (sa_d / "common").mkdir(parents=True)

            game_payload = b"BALATRO_EXE_CONTENT_2026"
            (sa_c / "common" / "Balatro" / "Balatro.exe").write_bytes(game_payload)
            acf_c = sa_c / "appmanifest_2379780.acf"
            acf_c.write_text(
                f'"AppState"\n{{\n\t"appid"\t\t"2379780"\n\t"name"\t\t"Balatro"\n'
                f'\t"installdir"\t\t"Balatro"\n\t"SizeOnDisk"\t\t"{len(game_payload)}"\n}}\n',
                encoding="utf-8",
            )

            # Pre-existing libraryfolder.vdf on D: with custom contentid + label that MUST NOT be overwritten
            existing_lf_vdf = steam_d / "libraryfolder.vdf"
            original_lf_text = (
                '"libraryfolder"\n{\n\t"contentid"\t\t"765432109876"\n'
                '\t"label"\t\t"SecondaryNVMe"\n\t"launcherversion"\t\t"1730000000"\n}\n'
            )
            existing_lf_vdf.write_text(original_lf_text, encoding="utf-8")
            original_lf_sha = sha256_file(existing_lf_vdf)

            # Pre-existing libraryfolders.vdf with rich metadata + existing game 620 on D:
            vdf_file = sa_c / "libraryfolders.vdf"
            vdf_file.write_text(
                '"libraryfolders"\n{\n'
                '\t"0"\n\t{\n'
                f'\t\t"path"\t\t"{steam_c}"\n'
                '\t\t"label"\t\t"PrimaryOS"\n'
                '\t\t"apps"\n\t\t{\n\t\t\t"2379780"\t\t"24"\n\t\t}\n'
                "\t}\n"
                '\t"1"\n\t{\n'
                f'\t\t"path"\t\t"{steam_d}"\n'
                '\t\t"label"\t\t"SecondaryNVMe"\n'
                '\t\t"contentid"\t\t"765432109876"\n'
                '\t\t"totalsize"\t\t"1024209543168"\n'
                '\t\t"update_clean_bytes_tally"\t\t"16384"\n'
                '\t\t"apps"\n\t\t{\n\t\t\t"620"\t\t"11450200"\n\t\t}\n'
                "\t}\n"
                "}\n",
                encoding="utf-8",
            )

            dual_ntfs_volumes = [
                {
                    "letter": "C",
                    "root": "C:\\",
                    "fs": "NTFS",
                    "label": "OS",
                    "free_bytes": 250 * 1024**3,
                    "total_bytes": 1000 * 1024**3,
                    "drive_type": 3,
                },
                {
                    "letter": "D",
                    "root": "D:\\",
                    "fs": "NTFS",
                    "label": "SecondaryNVMe",
                    "free_bytes": 700 * 1024**3,
                    "total_bytes": 1000 * 1024**3,
                    "drive_type": 3,
                },
            ]
            tx = _SandboxedHandheldTransport(root, volumes=dual_ntfs_volumes)
            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(steam_c),
                steam_libraries=[str(steam_c), str(steam_d)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=dual_ntfs_volumes,
                backup_root=str(root / "AllyCompanion"),
                user_profile=str(tx.user_profile),
            )

            with mock.patch("ally_companion.features.storage.discover_environment", return_value=fake_env):
                inv = list_installed_games(tx)
            vol_d = next(v for v in inv["volumes"] if v["letter"] == "D")
            self.assertTrue(vol_d["is_ntfs"])
            self.assertTrue(vol_d["journaled"])
            self.assertTrue(vol_d["symlink_ready"])
            self.assertEqual(vol_d["fs_note"], "D: is NTFS (journaled & symlink-ready)")

            orig_run_py = tx.run_python

            def _remap_d_lib(script: str, timeout: int = 30) -> CommandResult:
                mapped = script.replace(json.dumps(r"D:\SteamLibrary"), json.dumps(str(steam_d)))
                return orig_run_py(mapped, timeout=timeout)

            hw = HardwareProfile(
                manufacturer="ASUSTeK COMPUTER INC.",
                model="ROG Ally RC71L_RC71L",
                system_family="ROG Ally",
                device_class="rog_ally_z1",
                friendly_name="ASUS ROG Ally (2023 RC71L)",
                total_ram_gb=16.0,
                os_caption="Windows 11 Home",
                os_build="26200",
                advisories=[],
            )

            with (
                mock.patch("ally_companion.features.storage.detect_hardware_profile", return_value=hw),
                mock.patch("ally_companion.features.storage.list_installed_games", return_value=inv),
                mock.patch.object(tx, "run_python", side_effect=_remap_d_lib),
            ):
                dry_preview = preview_or_move_steam_game(
                    tx,
                    appid="2379780",
                    dest_drive_letter="D",
                    dry_run=True,
                )
                self.assertTrue(dry_preview["dry_run"])
                self.assertEqual(dry_preview["dest_fs"], "NTFS")
                self.assertTrue(dry_preview["dest_journaled"])
                self.assertTrue(dry_preview["dest_symlink_ready"])
                self.assertEqual(dry_preview["dest_fs_note"], "D: is NTFS (journaled & symlink-ready)")
                self.assertEqual(dry_preview["advisories"], [])

                move_out = preview_or_move_steam_game(
                    tx,
                    appid="2379780",
                    dest_drive_letter="D",
                    dry_run=False,
                )

            self.assertTrue(move_out["ok"])
            self.assertTrue(move_out["preserved_libraryfolder_vdf"])
            self.assertEqual(move_out["dest_fs_note"], "D: is NTFS (journaled & symlink-ready)")
            # Pre-existing libraryfolder.vdf was never overwritten
            self.assertEqual(sha256_file(existing_lf_vdf), original_lf_sha)
            self.assertEqual(existing_lf_vdf.read_text(encoding="utf-8"), original_lf_text)

            # Pre-existing libraryfolders.vdf metadata & other installed apps remain completely intact
            updated_vdf = vdf_file.read_text(encoding="utf-8")
            self.assertIn('"SecondaryNVMe"', updated_vdf)
            self.assertIn('"765432109876"', updated_vdf)
            self.assertIn('"1024209543168"', updated_vdf)
            self.assertIn('"16384"', updated_vdf)
            self.assertIn('"620"', updated_vdf)
            self.assertIn('"2379780"', updated_vdf)
            self.assertNotIn("AllyCompanionLibrary", updated_vdf)

            # Sub-case: pre-existing libraryfolder.vdf on an unregistered SteamLibrary preserves its label & contentid
            steam_e = root / "DriveE" / "SteamLibrary"
            (steam_e / "steamapps" / "common").mkdir(parents=True)
            unreg_lf = steam_e / "libraryfolder.vdf"
            unreg_lf_txt = '"libraryfolder"\n{\n\t"contentid"\t\t"9911223344"\n\t"label"\t\t"PortableCard"\n}\n'
            unreg_lf.write_text(unreg_lf_txt, encoding="utf-8")

            (sa_c / "common" / "Celeste").mkdir(parents=True)
            (sa_c / "common" / "Celeste" / "Celeste.exe").write_bytes(b"CELESTE_EXE")
            acf_celeste = sa_c / "appmanifest_504230.acf"
            acf_celeste.write_text(
                '"AppState"\n{\n\t"appid"\t\t"504230"\n\t"name"\t\t"Celeste"\n'
                '\t"installdir"\t\t"Celeste"\n\t"SizeOnDisk"\t\t"11"\n}\n',
                encoding="utf-8",
            )
            inv_with_e = {
                "volumes": [
                    *inv["volumes"],
                    {
                        "letter": "E",
                        "root": "E:\\",
                        "fs": "exFAT",
                        "label": "",
                        "free_bytes": 120 * 1024**3,
                        "total_bytes": 256 * 1024**3,
                        "drive_type": 2,
                    },
                ],
                "steam_path": str(steam_c),
                "steam_libraries": [str(steam_c), str(steam_d)],
                "games": [
                    {
                        "store": "steam",
                        "id": "504230",
                        "name": "Celeste",
                        "drive": "C",
                        "library": str(steam_c),
                        "installdir": "Celeste",
                        "install_dir": str(sa_c / "common" / "Celeste"),
                        "size_bytes": 11,
                        "acf_path": str(acf_celeste),
                        "filesystem": "NTFS",
                        "can_move_to_sd": True,
                    }
                ],
            }

            def _remap_e_lib(script: str, timeout: int = 30) -> CommandResult:
                mapped = script.replace(json.dumps(r"E:\SteamLibrary"), json.dumps(str(steam_e)))
                return orig_run_py(mapped, timeout=timeout)

            with (
                mock.patch("ally_companion.features.storage.detect_hardware_profile", return_value=hw),
                mock.patch("ally_companion.features.storage.list_installed_games", return_value=inv_with_e),
                mock.patch.object(tx, "run_python", side_effect=_remap_e_lib),
            ):
                move_e = preview_or_move_steam_game(
                    tx,
                    appid="504230",
                    dest_drive_letter="E",
                    dry_run=False,
                )
            self.assertTrue(move_e["ok"])
            self.assertTrue(move_e["preserved_libraryfolder_vdf"])
            self.assertEqual(unreg_lf.read_text(encoding="utf-8"), unreg_lf_txt)
            vdf_after_e = vdf_file.read_text(encoding="utf-8")
            self.assertIn('"PortableCard"', vdf_after_e)
            self.assertIn('"9911223344"', vdf_after_e)
            self.assertIn('"504230"', vdf_after_e)

    def test_powershell_scripts_structure_sandbox_params_and_brownfield_state_logic(self) -> None:
        setup_handheld = REPO_ROOT / "setup" / "Setup-Handheld-Remote.ps1"
        undo_handheld = REPO_ROOT / "setup" / "Undo-Handheld-Remote.ps1"
        setup_pc = REPO_ROOT / "setup" / "Setup-PC-Companion.ps1"

        for script_path in (setup_handheld, undo_handheld, setup_pc):
            self.assertTrue(script_path.is_file(), f"Missing script: {script_path}")
            raw_bytes = script_path.read_bytes()
            # Pure ASCII ensures BOM-less PowerShell 5.1 Windows-1252 parsing never corrupts characters
            self.assertTrue(all(b < 128 for b in raw_bytes), f"Non-ASCII byte in {script_path.name}")
            txt = raw_bytes.decode("ascii")
            self.assertIn("[string]$SandboxRoot = ''", txt)
            self.assertIn("[switch]$DryRun", txt)
            # Ensure no PowerShell 7-only operators sneak into PS 5.1 scripts
            self.assertNotIn("-AsHashtable", txt)
            self.assertNotIn("??", txt)
            # Balanced curly braces
            self.assertEqual(txt.count("{"), txt.count("}"), f"Unbalanced braces in {script_path.name}")

        setup_txt = setup_handheld.read_text(encoding="utf-8")
        undo_txt = undo_handheld.read_text(encoding="utf-8")

        # Pre-existing state must be inspected BEFORE Add-WindowsCapability installs sshd/default firewall rule
        state_capture_pos = setup_txt.index("Get-PreExistingSshdState -Sandboxed")
        fw_capture_pos = setup_txt.index("Get-PreExistingFirewallState -Sandboxed")
        add_cap_pos = setup_txt.index("Add-WindowsCapability -Online")
        self.assertLess(state_capture_pos, add_cap_pos)
        self.assertLess(fw_capture_pos, add_cap_pos)

        # Verify ally_companion_ssh_state.json recording and Private firewall subnet merging
        self.assertIn("ally_companion_ssh_state.json", setup_txt)
        for required_field in (
            "was_brownfield",
            "sshd_existed_before",
            "sshd_prior_status",
            "sshd_prior_start_type",
            "authorized_keys_existed_before",
            "authorized_public_key",
            "added_public_keys",
            "firewall_rule_existed_before",
            "prior_firewall_remote_addresses",
        ):
            self.assertIn(required_field, setup_txt)
            self.assertIn(required_field.split("_")[0], undo_txt)

        self.assertIn("Test-FirewallProfileIncludesPrivate", setup_txt)
        self.assertIn("^(?i)(Any|\\*)$", setup_txt)

        # Verify Undo-Handheld-Remote.ps1 brownfield vs fresh branches, no-active-state idempotency guard, and -RemoveLocalApp option
        self.assertIn("[switch]$RemoveLocalApp", undo_txt)
        self.assertIn("ally_companion_ssh_state.json", undo_txt)
        self.assertIn("$NoActiveCompanionSshState = (-not $StateObj -and -not $HasBackup)", undo_txt)
        self.assertIn("if ($NoActiveCompanionSshState)", undo_txt)
        self.assertIn("ally-companion(?:", undo_txt)
        self.assertIn("if ($PreserveBrownfield)", undo_txt)
        self.assertIn("Programs\\AllyCompanion", undo_txt)
        self.assertIn("Ally Companion.lnk", undo_txt)
        self.assertIn("if ($RemoveLocalApp)", undo_txt)

        # Verify Launch Ally Companion.cmd and provisioning._EMBEDDED_LAUNCH_CMD quote "%%~P" on every invocation
        from ally_companion import provisioning as prov_mod

        launch_cmd_path = REPO_ROOT / "launchers" / "Launch Ally Companion.cmd"
        for label, cmd_src in (
            ("launchers/Launch Ally Companion.cmd", launch_cmd_path.read_text(encoding="utf-8")),
            ("provisioning._EMBEDDED_LAUNCH_CMD", prov_mod._EMBEDDED_LAUNCH_CMD),
        ):
            self.assertIn('"%%~P" -c', cmd_src, label)
            self.assertIn('"%%~P" -m ally_companion', cmd_src, label)
            for ln in cmd_src.splitlines():
                stripped_ln = ln.strip()
                if "%%~P" in stripped_ln and not stripped_ln.lower().startswith("rem "):
                    self.assertNotRegex(
                        stripped_ln,
                        r'(?<!")%%~P(?!")',
                        f"Unquoted %%~P in {label}: {stripped_ln}",
                    )

        # Verify Setup-Handheld-Mobile.ps1 filters WindowsApps stubs and configures src WorkingDirectory + PYTHONPATH
        setup_mobile = REPO_ROOT / "setup" / "Setup-Handheld-Mobile.ps1"
        mobile_txt = setup_mobile.read_text(encoding="utf-8")
        self.assertTrue(all(b < 128 for b in setup_mobile.read_bytes()))
        self.assertIn("function Find-RealPython310", mobile_txt)
        self.assertIn("WindowsApps", mobile_txt)
        self.assertIn("$env:PYTHONPATH", mobile_txt)
        self.assertIn("-WorkingDirectory $RepoSrc", mobile_txt)

        # Verify pairing_wizard bootstrap zip builder populates public key cleanly with the updated script
        sample_pub = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILM+rvN+TestKeyMaterialOnly0123456789abcdef= test@pc"
        if BASE_REPO_ROOT == REPO_ROOT:
            bundle = build_handheld_bootstrap_bundle(sample_pub, allowed_subnet="192.168.10.0/24")
            with zipfile.ZipFile(io.BytesIO(bundle), "r") as zf:
                embedded_ps1 = zf.read("Setup-Handheld-Remote.ps1").decode("utf-8")
            self.assertIn(sample_pub, embedded_ps1)
            self.assertIn("ally_companion_ssh_state.json", embedded_ps1)
        else:
            self.assertIn("[string]$AuthorizedPublicKey = ''", setup_txt)
            populated = setup_txt.replace(
                "[string]$AuthorizedPublicKey = ''",
                f"[string]$AuthorizedPublicKey = '{sample_pub}'",
                1,
            )
            self.assertIn(sample_pub, populated)

        # If a PowerShell runtime (powershell.exe or pwsh) is available on this host, execute full sandbox E2E!
        ps_bin = shutil.which("powershell.exe") or shutil.which("powershell") or shutil.which("pwsh")
        if ps_bin:
            with tempfile.TemporaryDirectory() as sb_tmp:
                sb_root = Path(sb_tmp)
                # 1. PC keygen in sandbox
                r_pc = subprocess.run(
                    [
                        ps_bin,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(setup_pc),
                        "-SandboxRoot",
                        str(sb_root),
                        "-HandheldHost",
                        "192.168.50.25",
                        "-HandheldUser",
                        "Player",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                self.assertEqual(r_pc.returncode, 0, r_pc.stderr or r_pc.stdout)
                exported_pub = (sb_root / "Desktop" / "handheld-key.pub.txt").read_text(encoding="utf-8").strip()
                self.assertTrue(exported_pub.startswith("ssh-ed25519 "))

                # 2. Brownfield handheld pre-seeded with existing SSH key, sshd_config, running service, and subnet
                ssh_sb = sb_root / "ProgramData" / "ssh"
                ssh_sb.mkdir(parents=True, exist_ok=True)
                prior_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPreExistingOwnerKey000000000000000000000001 owner@workstation"
                (ssh_sb / "administrators_authorized_keys").write_text(prior_key + "\r\n", encoding="utf-8")
                (ssh_sb / "sshd_config").write_text("Port 22\r\n# Custom brownfield sshd_config\r\n", encoding="utf-8")
                (ssh_sb / "_sandbox_sshd_service.json").write_text(
                    json.dumps({"existed": True, "status": "Running", "start_type": "Automatic"}),
                    encoding="utf-8",
                )
                (ssh_sb / "_sandbox_firewall.json").write_text(
                    json.dumps({
                        "existed": True,
                        "enabled": True,
                        "profile": "Private",
                        "remote_addresses": ["172.16.42.0/24"],
                    }),
                    encoding="utf-8",
                )
                local_app = sb_root / "LocalAppData" / "Programs" / "AllyCompanion"
                local_app.mkdir(parents=True)
                (local_app / "app.txt").write_text("standalone", encoding="utf-8")
                (sb_root / "Desktop" / "Ally Companion.lnk").write_text("shortcut", encoding="utf-8")

                # 2a. Running Undo BEFORE Ally Companion ever configured SSH must leave brownfield files untouched!
                r_pre_undo = subprocess.run(
                    [
                        ps_bin,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(undo_handheld),
                        "-SandboxRoot",
                        str(sb_root),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                self.assertEqual(r_pre_undo.returncode, 0, r_pre_undo.stderr or r_pre_undo.stdout)
                self.assertIn(prior_key, (ssh_sb / "administrators_authorized_keys").read_text(encoding="utf-8"))
                self.assertIn("Custom brownfield sshd_config", (ssh_sb / "sshd_config").read_text(encoding="utf-8"))
                self.assertEqual(
                    json.loads((ssh_sb / "_sandbox_sshd_service.json").read_text(encoding="utf-8"))["status"],
                    "Running",
                )

                r_setup = subprocess.run(
                    [
                        ps_bin,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(setup_handheld),
                        "-SandboxRoot",
                        str(sb_root),
                        "-AuthorizedPublicKey",
                        exported_pub,
                        "-AllowedUser",
                        "Player",
                        "-AllowedSubnet",
                        "192.168.50.0/24",
                        "-ReplaceExistingConfig",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                self.assertEqual(r_setup.returncode, 0, r_setup.stderr or r_setup.stdout)
                merged_fw = json.loads((ssh_sb / "_sandbox_firewall.json").read_text(encoding="utf-8"))
                self.assertIn("172.16.42.0/24", merged_fw["remote_addresses"])
                self.assertIn("192.168.50.0/24", merged_fw["remote_addresses"])

                # 3. Undo without -RemoveLocalApp keeps pre-existing key, prior firewall, prior sshd, and local app
                r_undo = subprocess.run(
                    [
                        ps_bin,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(undo_handheld),
                        "-SandboxRoot",
                        str(sb_root),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                self.assertEqual(r_undo.returncode, 0, r_undo.stderr or r_undo.stdout)
                keys_after = (ssh_sb / "administrators_authorized_keys").read_text(encoding="utf-8")
                self.assertIn(prior_key, keys_after)
                self.assertNotIn(exported_pub, keys_after)
                self.assertIn("Custom brownfield sshd_config", (ssh_sb / "sshd_config").read_text(encoding="utf-8"))
                restored_fw = json.loads((ssh_sb / "_sandbox_firewall.json").read_text(encoding="utf-8"))
                self.assertEqual(restored_fw["remote_addresses"], ["172.16.42.0/24"])
                self.assertTrue((local_app / "app.txt").is_file())
                self.assertTrue((sb_root / "Desktop" / "Ally Companion.lnk").is_file())

                # 4. Second Undo WITH -RemoveLocalApp (when ally_companion_ssh_state.json is already deleted)
                # MUST NOT wipe pre-existing brownfield SSH keys, firewall rule, sshd_config, or sshd service!
                r_undo_2 = subprocess.run(
                    [
                        ps_bin,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(undo_handheld),
                        "-SandboxRoot",
                        str(sb_root),
                        "-RemoveLocalApp",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                self.assertEqual(r_undo_2.returncode, 0, r_undo_2.stderr or r_undo_2.stdout)
                self.assertTrue((ssh_sb / "administrators_authorized_keys").is_file())
                self.assertIn(prior_key, (ssh_sb / "administrators_authorized_keys").read_text(encoding="utf-8"))
                self.assertIn("Custom brownfield sshd_config", (ssh_sb / "sshd_config").read_text(encoding="utf-8"))
                fw_after_2 = json.loads((ssh_sb / "_sandbox_firewall.json").read_text(encoding="utf-8"))
                self.assertTrue(fw_after_2["existed"])
                self.assertEqual(fw_after_2["remote_addresses"], ["172.16.42.0/24"])
                svc_after_2 = json.loads((ssh_sb / "_sandbox_sshd_service.json").read_text(encoding="utf-8"))
                self.assertEqual(svc_after_2["status"], "Running")
                self.assertFalse(local_app.exists())
                self.assertFalse((sb_root / "Desktop" / "Ally Companion.lnk").exists())

    def test_mobile_powershell_setup_and_undo_sandbox_dryrun_and_missing_cryptography_guard(self) -> None:
        setup_mob = REPO_ROOT / "setup" / "Setup-Handheld-Mobile.ps1"
        undo_mob = REPO_ROOT / "setup" / "Undo-Handheld-Mobile.ps1"
        setup_txt = setup_mob.read_text(encoding="utf-8")
        undo_txt = undo_mob.read_text(encoding="utf-8")

        self.assertIn("import cryptography", setup_txt)
        self.assertIn("cryptography>=42.0", setup_txt)
        self.assertIn("[switch]$InstallDependencies", setup_txt)
        self.assertIn("agent_cert.pem", setup_txt)
        self.assertIn("cryptography_installed", setup_txt)
        self.assertLess(
            setup_txt.index("cryptography_installed"),
            setup_txt.index("if ($DryRun)"),
            "Setup-Handheld-Mobile.ps1 must probe Python/cryptography and populate $PlanObject before exiting on -DryRun",
        )
        self.assertIn("*S-1-5-18", setup_txt)
        self.assertIn("*S-1-5-32-544", setup_txt)
        self.assertIn(".paired_devices.pending_session.json", undo_txt)
        self.assertIn("[switch]$KeepPairedDevices", undo_txt)

        for remote_ps1_name in ("Setup-Handheld-Remote.ps1", "Undo-Handheld-Remote.ps1"):
            remote_txt = (REPO_ROOT / "setup" / remote_ps1_name).read_text(encoding="utf-8")
            self.assertIn("*S-1-5-18:(F)", remote_txt)
            self.assertIn("*S-1-5-32-544:(F)", remote_txt)

        ps_bin = shutil.which("pwsh") or shutil.which("powershell") or shutil.which("powershell.exe")
        if not ps_bin:
            return

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sb = root / "mob_sandbox"

            # Create a wrapper script simulating a bare stdlib Python without cryptography
            no_crypto_py = root / ("fake_stdlib_py.cmd" if os.name == "nt" else "fake_stdlib_py.sh")
            if os.name == "nt":
                no_crypto_py.write_text(
                    f'@"{sys.executable}" -S -c "import sys; sys.exit(1 if \'cryptography\' in \' \'.join(sys.argv) else 0)" %*\r\n',
                    encoding="utf-8",
                )
            else:
                no_crypto_py.write_text(
                    "#!/bin/sh\n"
                    'case "$*" in\n'
                    '  *cryptography*|*ensure_tls_identity*) exit 1 ;;\n'
                    "esac\n"
                    f'exec "{sys.executable}" "$@"\n',
                    encoding="utf-8",
                )
                no_crypto_py.chmod(0o755)

            # 1. Dry-run JSON check
            r_dry = subprocess.run(
                [
                    ps_bin,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(setup_mob),
                    "-DryRun",
                    "-PythonPath",
                    str(no_crypto_py),
                    "-AllowedSubnet",
                    "192.168.77.0/24",
                ],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            self.assertEqual(r_dry.returncode, 0, r_dry.stderr or r_dry.stdout)
            self.assertTrue(r_dry.stdout.strip().startswith("{"), f"no plan came back: {r_dry.stdout!r}, {r_dry.stderr!r}")
            dry_json = json.loads(r_dry.stdout)
            self.assertFalse(dry_json["cryptography_installed"])
            self.assertEqual(dry_json["firewall_rule"]["profile"], "Private")
            self.assertIn("192.168.77.0/24", dry_json["firewall_rule"]["remote_address"])

            # 2. StartupMode OnLogon MUST fail closed when cryptography is absent
            r_fail_onlogon = subprocess.run(
                [
                    ps_bin,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(setup_mob),
                    "-SandboxRoot",
                    str(sb),
                    "-StartupMode",
                    "OnLogon",
                    "-PythonPath",
                    str(no_crypto_py),
                ],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            self.assertNotEqual(r_fail_onlogon.returncode, 0)
            self.assertIn("cryptography", (r_fail_onlogon.stderr + r_fail_onlogon.stdout).lower())

            # 3. Real Python sandbox setup + -KeepTlsCert undo + full undo cleaning .paired_devices.pending_session.json
            r_ok = subprocess.run(
                [
                    ps_bin,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(setup_mob),
                    "-SandboxRoot",
                    str(sb),
                    "-PythonPath",
                    sys.executable,
                ],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            self.assertEqual(r_ok.returncode, 0, r_ok.stderr or r_ok.stdout)
            cfg_sb = sb / ".ally-companion"
            self.assertTrue((cfg_sb / "mobile_setup_state.json").is_file())
            self.assertTrue((cfg_sb / "tls" / "agent_cert.pem").is_file())

            (cfg_sb / "paired_devices.json").write_text('{"devices":[]}', encoding="utf-8")
            (cfg_sb / ".paired_devices.pending_session.json").write_text('{"token":"x"}', encoding="utf-8")

            r_undo_keep = subprocess.run(
                [
                    ps_bin,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(undo_mob),
                    "-SandboxRoot",
                    str(sb),
                    "-KeepTlsCert",
                ],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            self.assertEqual(r_undo_keep.returncode, 0, r_undo_keep.stderr or r_undo_keep.stdout)
            self.assertTrue((cfg_sb / "tls" / "agent_cert.pem").is_file())
            self.assertFalse((cfg_sb / "paired_devices.json").exists())
            self.assertFalse((cfg_sb / ".paired_devices.pending_session.json").exists())
            self.assertFalse((cfg_sb / "mobile_setup_state.json").exists())

            r_undo_full = subprocess.run(
                [
                    ps_bin,
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    str(undo_mob),
                    "-SandboxRoot",
                    str(sb),
                ],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            self.assertEqual(r_undo_full.returncode, 0, r_undo_full.stderr or r_undo_full.stdout)
            self.assertFalse((cfg_sb / "tls").exists())

    def test_staged_files_have_zero_python310_fstring_backslashes(self) -> None:
        # Ensure compatibility with Python 3.10 where backslashes inside {...} f-string expressions fail to parse
        fstring_expr_backslash = re.compile(r"""f['"]{1,3}[^'"]*\{[^}]*\\[^}]*\}""")
        for py_path in (REPO_ROOT / "src").rglob("*.py"):
            txt = py_path.read_text(encoding="utf-8")
            for lineno, line in enumerate(txt.splitlines(), start=1):
                if line.lstrip().startswith("#"):
                    continue
                self.assertIsNone(
                    fstring_expr_backslash.search(line),
                    f"Potential Python 3.10 f-string backslash at {py_path}:{lineno}",
                )

    def test_round4_embedded_shortcut_ps1_byte_parity_and_macos_command_bash_syntax(self) -> None:
        from ally_companion.provisioning import (
            _EMBEDDED_SHORTCUT_PS1,
            _normalize_windows_script_bytes,
        )

        shortcut_ps1_path = REPO_ROOT / "launchers" / "install_windows_shortcut.ps1"
        self.assertTrue(shortcut_ps1_path.is_file())
        disk_crlf = _normalize_windows_script_bytes(shortcut_ps1_path.read_bytes())
        embedded_crlf = _normalize_windows_script_bytes(_EMBEDDED_SHORTCUT_PS1.encode("utf-8"))
        self.assertEqual(disk_crlf, embedded_crlf)

        macos_cmd = REPO_ROOT / "launchers" / "Launch Ally Companion.command"
        self.assertTrue(macos_cmd.is_file())
        if os.name != "nt":
            bash_bin = shutil.which("bash") or "/bin/bash"
            chk = subprocess.run(
                [bash_bin, "-n", str(macos_cmd)],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            self.assertEqual(chk.returncode, 0, chk.stderr or chk.stdout)

    def test_round5_convert_ip_to_subnet_cidr_uint32_and_octet_bounds(self) -> None:
        from ally_companion.pairing_wizard import _FALLBACK_SETUP_HANDHELD_PS1

        remote_ps1 = (REPO_ROOT / "setup" / "Setup-Handheld-Remote.ps1").read_text(encoding="utf-8")
        mobile_ps1 = (REPO_ROOT / "setup" / "Setup-Handheld-Mobile.ps1").read_text(encoding="utf-8")

        fn_blocks: list[str] = []
        for label, src in (
            ("Setup-Handheld-Remote.ps1", remote_ps1),
            ("Setup-Handheld-Mobile.ps1", mobile_ps1),
            ("_FALLBACK_SETUP_HANDHELD_PS1", _FALLBACK_SETUP_HANDHELD_PS1),
        ):
            self.assertNotIn("0xFFFFFFFF", src, f"{label} still contains signed 0xFFFFFFFF literal")
            self.assertIsNone(
                re.search(r"\[uint32\]\s*\(\s*\[uint64\][^\n)]*-shl\s*\(32\s*-\s*\$prefix\)\s*\)", src),
                f"{label} still contains unmasked [uint32](... -shl ...) overflow cast",
            )
            m = re.search(
                r"(function Convert-IpToSubnetCidr\([^\n]+\r?\n(?:.*?\r?\n)*?\})",
                src,
            )
            self.assertIsNotNone(m, f"Convert-IpToSubnetCidr not found in {label}")
            assert m is not None
            fn_blocks.append(m.group(1).replace("\r\n", "\n").strip())

        self.assertEqual(fn_blocks[0], fn_blocks[1])
        self.assertEqual(fn_blocks[0], fn_blocks[2])
        self.assertIn("-not $IsSandbox -and $OnWindows", mobile_ps1)

        ps_bin = shutil.which("pwsh") or shutil.which("powershell")
        if ps_bin:
            ps_check = (
                fn_blocks[0]
                + "\n"
                + "$out = @{\n"
                + "  c1 = (Convert-IpToSubnetCidr -IpAddress '192.168.1.50' -PrefixLength 24)\n"
                + "  c2 = (Convert-IpToSubnetCidr -IpAddress '10.20.30.40' -PrefixLength 24)\n"
                + "  c3 = (Convert-IpToSubnetCidr -IpAddress '172.16.45.9' -PrefixLength 20)\n"
                + "  c4 = (Convert-IpToSubnetCidr -IpAddress '255.255.255.254' -PrefixLength 30)\n"
                + "  bad = (Convert-IpToSubnetCidr -IpAddress '999.1.1.1' -PrefixLength 24)\n"
                + "}\n"
                + "Write-Output ($out | ConvertTo-Json -Compress)\n"
            )
            res = subprocess.run(
                [ps_bin, "-NoProfile", "-Command", ps_check],
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr or res.stdout)
            parsed = json.loads(res.stdout.strip())
            self.assertEqual(parsed["c1"], "192.168.1.0/24")
            self.assertEqual(parsed["c2"], "10.20.30.0/24")
            self.assertEqual(parsed["c3"], "172.16.32.0/20")
            self.assertEqual(parsed["c4"], "255.255.255.252/30")
            self.assertEqual(parsed["bad"], "")

            with tempfile.TemporaryDirectory() as sb_tmp:
                for script_p in (
                    REPO_ROOT / "setup" / "Setup-Handheld-Remote.ps1",
                    REPO_ROOT / "setup" / "Setup-Handheld-Mobile.ps1",
                ):
                    cmd = [
                        ps_bin,
                        "-NoProfile",
                        "-ExecutionPolicy",
                        "Bypass",
                        "-File",
                        str(script_p),
                        "-SandboxRoot",
                        sb_tmp,
                        "-DryRun",
                    ]
                    if script_p.name == "Setup-Handheld-Remote.ps1":
                        cmd.extend(
                            [
                                "-AuthorizedPublicKey",
                                "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAILM+rvN+TestKeyMaterialOnly0123456789abcdef= test@pc",
                            ]
                        )
                    dry_r = subprocess.run(cmd, capture_output=True, text=True, timeout=90, check=False)
                    self.assertEqual(dry_r.returncode, 0, dry_r.stderr or dry_r.stdout)

    def test_round5_snapshot_junction_and_bracketed_glob_and_cleaner_root_guards(self) -> None:
        from unittest import mock

        from ally_companion.discovery.paths import DiscoveredEnvironment
        from ally_companion.features import cleaner, snapshot
        from ally_companion.safety import SafetyViolationError

        with self.assertRaises(SafetyViolationError):
            cleaner._validate_shadercache_library_root("/")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bracket_lib = root / "Games [SD]" / "SteamLibrary"
            sa = bracket_lib / "steamapps"
            (sa / "common" / "Stardew Valley").mkdir(parents=True)
            (sa / "appmanifest_413150.acf").write_text(
                '"AppState"\n{\n\t"appid"\t\t"413150"\n\t"name"\t\t"Stardew Valley"\n\t"installdir"\t\t"Stardew Valley"\n\t"SizeOnDisk"\t\t"2048"\n}\n',
                encoding="utf-8",
            )
            sc_kept = sa / "shadercache" / "413150"
            sc_orphan = sa / "shadercache" / "999999"
            sc_kept.mkdir(parents=True)
            sc_orphan.mkdir(parents=True)
            (sc_kept / "pipeline.cache").write_bytes(b"K" * 512)
            (sc_orphan / "pipeline.cache").write_bytes(b"O" * 768)

            xbox_root = root / "XboxGames"
            real_game = xbox_root / "RealTitle"
            real_game.mkdir(parents=True)
            (real_game / "game.bin").write_bytes(b"G" * 1024)
            reparse_sub = real_game / "MountedJunction"
            reparse_sub.mkdir()
            (reparse_sub / "huge_cross_vol.bin").write_bytes(b"H" * 65536)
            reparse_top = xbox_root / "JunctionTitle"
            reparse_top.mkdir()
            (reparse_top / "other.bin").write_bytes(b"J" * 32768)

            class _JunctionSimTransport(_SandboxedHandheldTransport):
                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    wrapper = (
                        "import os as _os\n"
                        "def _clean_rep(v):\n"
                        "    s = str(v)\n"
                        "    if s.startswith(('\\\\\\\\?\\\\', '//?/')):\n"
                        "        s = s[4:]\n"
                        "    return _os.path.normcase(_os.path.abspath(s)).rstrip('\\\\/')\n"
                        f"_rep_paths = {{_clean_rep({json.dumps(str(reparse_sub))}), _clean_rep({json.dumps(str(reparse_top))})}}\n"
                        "_orig_lstat = _os.lstat\n"
                        "_orig_scandir = _os.scandir\n"
                        "class _FakeStat:\n"
                        "    def __init__(self, st):\n"
                        "        self._st = st\n"
                        "        self.st_file_attributes = 0x400\n"
                        "    def __getattr__(self, name):\n"
                        "        return getattr(self._st, name)\n"
                        "def _patched_lstat(p, *a, **kw):\n"
                        "    st = _orig_lstat(p, *a, **kw)\n"
                        "    if _clean_rep(p) in _rep_paths:\n"
                        "        return _FakeStat(st)\n"
                        "    return st\n"
                        "class _FakeDirEntry:\n"
                        "    def __init__(self, de):\n"
                        "        self._de = de\n"
                        "    def stat(self, *a, **kw):\n"
                        "        st = self._de.stat(*a, **kw)\n"
                        "        if _clean_rep(self._de.path) in _rep_paths:\n"
                        "            return _FakeStat(st)\n"
                        "        return st\n"
                        "    def __getattr__(self, name):\n"
                        "        return getattr(self._de, name)\n"
                        "class _FakeScanIter:\n"
                        "    def __init__(self, it):\n"
                        "        self._it = it\n"
                        "    def __enter__(self):\n"
                        "        self._it.__enter__()\n"
                        "        return self\n"
                        "    def __exit__(self, *exc):\n"
                        "        return self._it.__exit__(*exc)\n"
                        "    def __iter__(self):\n"
                        "        for e in self._it:\n"
                        "            yield _FakeDirEntry(e)\n"
                        "_os.lstat = _patched_lstat\n"
                        "_os.scandir = lambda p='.': _FakeScanIter(_orig_scandir(p))\n"
                        f"steam_libs_override = [{json.dumps(str(bracket_lib))}]\n"
                        f"xbox_roots_override = [{json.dumps(str(xbox_root))}]\n"
                    )
                    patched = script.replace(
                        "scan_installed_games(libs, xbox_roots, vols)",
                        "scan_installed_games(steam_libs_override, xbox_roots_override, vols)",
                    )
                    return super().run_python(wrapper + patched, timeout=timeout)

            tx = _JunctionSimTransport(root)
            snap = snapshot.collect_overview_snapshot(tx)
            steam_ids = {g["id"] for g in snap["games"] if g["store"] == "steam"}
            self.assertIn("413150", steam_ids)
            xbox_games = {g["name"]: g for g in snap["games"] if g["store"] == "xbox"}
            self.assertIn("RealTitle", xbox_games)
            self.assertNotIn("JunctionTitle", xbox_games)
            self.assertEqual(xbox_games["RealTitle"]["size_bytes"], 1024)

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(bracket_lib),
                steam_libraries=[str(bracket_lib)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[],
                backup_root=str(root / "AllyCompanion"),
                user_profile=str(root / "User"),
            )
            with mock.patch("ally_companion.features.cleaner.discover_environment", return_value=fake_env):
                clean_preview = cleaner.preview_or_clean_orphaned_caches(
                    _SandboxedHandheldTransport(root),
                    dry_run=True,
                )
            self.assertTrue(clean_preview["ok"], clean_preview)
            flagged_ids = {it.get("appid") for it in clean_preview["items"]}
            self.assertIn("999999", flagged_ids)
            self.assertNotIn("413150", flagged_ids)


if __name__ == "__main__":
    unittest.main()
