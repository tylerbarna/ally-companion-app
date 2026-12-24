"""Unit and security tests for capabilities.py, media.py, and travel.py."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from typing import Any, final
from unittest import mock

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

from ally_companion import sync
from ally_companion.api.pairing import PairingManager
from ally_companion.api.tls import ensure_tls_identity
from ally_companion.config import CompanionConfig
from ally_companion.features import capabilities, media, travel
from ally_companion.jobs import JobManager
from ally_companion.safety import SafetyViolationError, sha256_file
from ally_companion.transport.base import (
    DEFAULT_TRANSFER_CHUNK_SIZE,
    CommandResult,
)
from ally_companion.transport.local_windows import _staged_copy_with_sha256


class _LocalPythonTransport:
    """Runs real Python payloads in a subprocess and performs SHA-256 staged transfers in temp dirs."""

    mode_name = "remote_ssh"
    target_label = "Test Handheld"

    def __init__(
        self,
        *,
        ps_returncode: int = 0,
        ps_stdout: str = '{"exit_code": 0}',
        ps_stderr: str = "",
        extra_env: dict[str, str] | None = None,
        tamper_downloads: bool = False,
    ) -> None:
        self.ps_returncode = ps_returncode
        self.ps_stdout = ps_stdout
        self.ps_stderr = ps_stderr
        self.extra_env = dict(extra_env or {})
        self.tamper_downloads = tamper_downloads
        self.ps_scripts: list[str] = []
        self.python_scripts: list[str] = []
        self.python_stdouts: list[str] = []

    def probe(self) -> dict[str, Any]:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        _ = timeout
        self.ps_scripts.append(script)
        return CommandResult(self.ps_returncode, self.ps_stdout, self.ps_stderr)

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.python_scripts.append(script)
        patched = script
        if "def probe_volumes_fallback():" in patched:
            patched = patched.replace("    import winreg", "    winreg = None")
            patched = patched.replace("vols = probe_volumes_fallback()", "vols = []")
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
        env = {
            **os.environ,
            "PYTHONDONTWRITEBYTECODE": "1",
            "ALLY_SECONDARY_DRIVE": "",
            **self.extra_env,
        }
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-u", "-"],
            input=patched,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
        self.python_stdouts.append(proc.stdout)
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
        if self.tamper_downloads:
            dst_p.write_bytes(dst_p.read_bytes() + b"corrupt")
        return {
            "ok": True,
            "bytes": written,
            "sha256": digest,
            "local_path": str(dst_p),
            "remote_path": str(src_p),
        }


@final
class _FakeHttpResponse:
    def __init__(self, payload: bytes) -> None:
        self._buf = io.BytesIO(payload)

    def read(self, size: int = -1) -> bytes:
        return self._buf.read(size)

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        _ = (exc_type, exc, tb)
        self._buf.close()


class TestCapabilitiesEngine(unittest.TestCase):
    def test_fresh_handheld_needs_setup_across_all_six_capabilities_with_zero_probe_latency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = CompanionConfig()
            cfg.config_directory = tmp  # type: ignore[attr-defined]
            tp = _LocalPythonTransport()
            fresh_snapshot = {
                "environment": {
                    "user_profile": r"C:\Users\Player",
                    "volumes": [
                        {"letter": "C", "fs": "NTFS", "free_bytes": 400 * 1024**3, "total_bytes": 512 * 1024**3}
                    ],
                    "emulation_roots": [],
                },
                "games": [],
                "streaming": {"detected": {"moonlight": False, "chiaki_ng": False, "emudeck": False, "es_de": False}},
                "capabilities_probe": {
                    "ludusavi_installed": False,
                    "retroarch_installed": False,
                    "installed_mod_loaders": [],
                    "nxm_handler_registered": False,
                    "tailscale_installed": False,
                    "tailscale_service": "not_installed",
                    "tailscale_ips": [],
                },
            }

            out = capabilities.inspect_capabilities(tp, cfg, snapshot=fresh_snapshot)
            self.assertTrue(out["ok"])
            self.assertEqual(len(tp.python_scripts), 0, "Snapshot path must add zero remote round-trips")
            self.assertEqual(set(out["capabilities"].keys()), set(capabilities.CAPABILITY_IDS))
            self.assertEqual(out["summary"]["needs_setup_count"], 6)
            self.assertEqual(out["summary"]["ready_count"], 1)
            self.assertEqual(out["capabilities"]["playtime"]["state"], "ready")  # it only needs a click on its own page

            for cap_id in (c for c in capabilities.CAPABILITY_IDS if c != "playtime"):
                cap = out["capabilities"][cap_id]
                self.assertEqual(cap["state"], "needs_setup", cap_id)
                self.assertFalse(cap["auto_detected"], cap_id)
                self.assertTrue(cap["overview"])
                self.assertGreaterEqual(len(cap["prerequisites"]), 1)
                self.assertGreaterEqual(len(cap["actions"]), 1)
                self.assertGreaterEqual(len(cap["walkthrough_steps"]), 2)

            # Without D:, backups go to the user's own folder.
            self.assertEqual(
                out["capabilities"]["saves"]["details"]["save_vault_path"],
                r"C:\Users\Player\AllyCompanion\Saves",
            )

    def test_brownfield_handheld_auto_detects_all_six_capabilities_ready_without_leaking_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_root = Path(tmp)
            ensure_tls_identity(tls_dir=cfg_root / "tls")
            pm = PairingManager(
                devices_path=cfg_root / "paired_devices.json",
                role="handheld",
                device_name="Handheld",
            )
            sess = pm.start_pairing(
                spki_sha256_b64url="spki_pin_sample_12345",
                endpoints=["https://127.0.0.1:8766"],
            )
            import base64

            from cryptography.hazmat.primitives import serialization
            from cryptography.hazmat.primitives.asymmetric.ed25519 import (
                Ed25519PrivateKey,
            )

            pub_raw = Ed25519PrivateKey.generate().public_key().public_bytes(
                serialization.Encoding.Raw,
                serialization.PublicFormat.Raw,
            )
            pub_b64 = base64.urlsafe_b64encode(pub_raw).rstrip(b"=").decode("ascii")
            pm.complete_pairing(
                pairing_token=sess.pairing_token,
                ed25519_pubkey_b64=pub_b64,
                client_name="Test Phone",
                platform="ios",
            )

            secret_nexus = "nx_secret_personal_key_99887766"
            cfg = CompanionConfig(nexus_api_key=secret_nexus, pc_streaming_host="192.168.50.10")
            cfg.config_directory = str(cfg_root)  # type: ignore[attr-defined]

            brownfield_snapshot = {
                "environment": {
                    "user_profile": r"C:\Users\Player",
                    "volumes": [
                        {"letter": "C", "fs": "NTFS", "free_bytes": 250 * 1024**3, "total_bytes": 1024 * 1024**3},
                        {"letter": "D", "fs": "exFAT", "free_bytes": 300 * 1024**3, "total_bytes": 512 * 1024**3},
                    ],
                    "emulation_roots": [r"D:\Emulation"],
                },
                "games": [
                    {
                        "store": "steam",
                        "id": "413150",
                        "name": "Stardew Valley",
                        "install_dir": r"C:\Program Files (x86)\Steam\steamapps\common\Stardew Valley",
                    }
                ],
                "streaming": {
                    "detected": {
                        "moonlight": True,
                        "chiaki_ng": True,
                        "emudeck": True,
                        "es_de": True,
                    }
                },
                "capabilities_probe": {
                    "ludusavi_installed": True,
                    "ludusavi_path": r"C:\Program Files\Ludusavi\ludusavi.exe",
                    "retroarch_installed": True,
                    "installed_mod_loaders": ["SMAPI", "RED4ext"],
                    "nxm_handler_registered": True,
                    "tailscale_installed": True,
                    "tailscale_service": "Running",
                    "tailscale_backend_state": "Running",
                    "tailscale_ips": ["100.64.22.45"],
                },
            }

            out = capabilities.inspect_capabilities(None, cfg, snapshot=brownfield_snapshot)
            serialized = json.dumps(out)
            self.assertNotIn(secret_nexus, serialized, "Nexus API key must never appear in capability output")

            self.assertEqual(out["summary"]["ready_count"], 7)
            self.assertEqual(out["summary"]["auto_detected_count"], 7)
            for cap_id in capabilities.CAPABILITY_IDS:
                cap = out["capabilities"][cap_id]
                self.assertEqual(cap["state"], "ready", cap_id)
                self.assertTrue(cap["auto_detected"], cap_id)

            self.assertEqual(out["capabilities"]["saves"]["details"]["save_vault_path"], r"D:\AllyCompanion\Saves")
            self.assertEqual(out["capabilities"]["emulation"]["details"]["sd_filesystem"], "exFAT")
            self.assertTrue(out["capabilities"]["mods"]["sub_capabilities"]["nexus"]["connected"])
            self.assertEqual(out["capabilities"]["phone_companion"]["details"]["paired_devices_count"], 1)
            self.assertEqual(out["capabilities"]["remote_tailscale"]["details"]["tailscale_ip"], "100.64.22.45")

    def test_standalone_batched_probe_and_hidden_tab_preferences(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            up = root / "Users" / "Player"
            steam_dir = up / "Steam"
            sa = steam_dir / "steamapps"
            game_dir = sa / "common" / "Stardew Valley"
            game_dir.mkdir(parents=True)
            (sa / "appmanifest_413150.acf").write_text(
                '"AppState"\n{\n\t"appid"\t"413150"\n\t"name"\t"Stardew Valley"\n\t"installdir"\t"Stardew Valley"\n}\n',
                encoding="utf-8",
            )
            (game_dir / "StardewModdingAPI.exe").write_bytes(b"MZ_SMAPI")

            tp = _LocalPythonTransport(
                extra_env={
                    "USERPROFILE": str(up),
                    "LOCALAPPDATA": str(up / "AppData" / "Local"),
                    "APPDATA": str(up / "AppData" / "Roaming"),
                }
            )
            cfg: dict[str, Any] = {"config_directory": str(root / "cfg")}
            # Standalone probe with snapshot=None executes exactly 1 batched Python call
            inspected = capabilities.inspect_capabilities(tp, cfg, snapshot=None)
            self.assertEqual(len(tp.python_scripts), 1)
            self.assertTrue(inspected["ok"])

            # Hide and show capability via setup actions
            hide_res = capabilities.run_capability_setup_action(
                None,
                cfg,
                capability_id="emulation",
                action_id="hide_capability",
            )
            self.assertTrue(hide_res["ok"])
            self.assertEqual(hide_res["updated_capability"]["state"], "hidden")
            self.assertIn("emulation", cfg["hidden_features"])

            show_res = capabilities.run_capability_setup_action(
                None,
                cfg,
                capability_id="emulation",
                action_id="show_capability",
            )
            self.assertEqual(show_res["updated_capability"]["state"], "needs_setup")
            self.assertNotIn("emulation", cfg["hidden_features"])

    def test_allowlist_rejects_unknown_capabilities_actions_and_injected_params(self) -> None:
        tp = _LocalPythonTransport()
        cfg = CompanionConfig()

        with self.assertRaises(SafetyViolationError):
            capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="kernel_driver",
                action_id="install_ludusavi",
            )

        with self.assertRaises(SafetyViolationError):
            capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="saves",
                action_id="arbitrary_powershell",
            )

        with self.assertRaises(SafetyViolationError):
            capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="saves",
                action_id="install_ludusavi",
                params={"package_id": "malicious.vendor.pkg"},
            )

        with self.assertRaises(SafetyViolationError):
            capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="emulation",
                action_id="set_custom_emulation_root",
                params={"path": r"C:\Windows\System32\Emulation"},
            )

        with self.assertRaises(SafetyViolationError):
            capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="mods",
                action_id="locate_custom_game_dir",
                params={"name": "Valorant", "install_dir": r"D:\Games\Valorant"},
            )

        with self.assertRaises(SafetyViolationError):
            capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="streaming",
                action_id="probe_sunshine_host",
                params={"host": "-oProxyCommand=evil"},
            )

        with self.assertRaises(SafetyViolationError):
            capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="streaming",
                action_id="probe_sunshine_host",
                params={"host": "192.168.1.20; calc.exe"},
            )

        self.assertEqual(len(tp.ps_scripts), 0, "Zero PowerShell executions may occur on rejected inputs")

    def test_verified_winget_ids_and_ludusavi_github_zip_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            up = root / "Users" / "Player"
            lad = up / "AppData" / "Local"
            lad.mkdir(parents=True)

            # 1. Verify exact winget package IDs for streaming/emulation/tailscale installers
            tp_ok = _LocalPythonTransport(
                ps_returncode=0,
                ps_stdout='{"exit_code": 0}',
                extra_env={"USERPROFILE": str(up), "LOCALAPPDATA": str(lad)},
            )
            cfg: dict[str, Any] = {"config_directory": str(root / "cfg")}
            for cap_id, act_id, expected_pkg in (
                ("emulation", "install_retroarch", "Libretro.RetroArch"),
                ("streaming", "install_moonlight", "MoonlightGameStreamingProject.Moonlight"),
                ("streaming", "install_chiaki", "StreetPea.chiaki-ng"),
                ("remote_tailscale", "install_tailscale", "Tailscale.Tailscale"),
            ):
                res = capabilities.run_capability_setup_action(
                    tp_ok,
                    cfg,
                    capability_id=cap_id,
                    action_id=act_id,
                )
                self.assertTrue(res["ok"])
                self.assertIn(f"winget install --id {expected_pkg} -e", tp_ok.ps_scripts[-1])

            # 2. Simulate winget failing (exit code 1) and verify GitHub Releases HTTPS .zip fallback
            zip_buf = io.BytesIO()
            fake_exe_payload = b"MZ_OFFICIAL_LUDUSAVI_WIN64_BINARY"
            with zipfile.ZipFile(zip_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ludusavi.exe", fake_exe_payload)
            valid_zip_bytes = zip_buf.getvalue()

            release_payload = json.dumps({
                "tag_name": "v0.31.0",
                "assets": [
                    {
                        "name": "ludusavi-v0.31.0-linux.tar.gz",
                        "browser_download_url": "https://github.com/mtkennerly/ludusavi/releases/download/v0.31.0/ludusavi-v0.31.0-linux.tar.gz",
                    },
                    {
                        "name": "ludusavi-v0.31.0-win64.zip",
                        "browser_download_url": "https://github.com/mtkennerly/ludusavi/releases/download/v0.31.0/ludusavi-v0.31.0-win64.zip",
                        "digest": f"sha256:{hashlib.sha256(valid_zip_bytes).hexdigest()}",
                    },
                ],
            }).encode("utf-8")

            requested_urls: list[str] = []

            def _mock_urlopen(req: Any, timeout: float = 30.0) -> _FakeHttpResponse:
                _ = timeout
                url = req.full_url if hasattr(req, "full_url") else str(req)
                requested_urls.append(url)
                if url == capabilities.LUDUSAVI_GITHUB_LATEST_API:
                    return _FakeHttpResponse(release_payload)
                if url.endswith("ludusavi-v0.31.0-win64.zip"):
                    return _FakeHttpResponse(valid_zip_bytes)
                raise AssertionError(f"Unexpected URL requested: {url}")

            tp_fallback = _LocalPythonTransport(
                ps_returncode=1,
                ps_stdout="",
                ps_stderr="winget source unavailable",
                extra_env={"USERPROFILE": str(up), "LOCALAPPDATA": str(lad)},
            )
            fb_res = capabilities.run_capability_setup_action(
                tp_fallback,
                cfg,
                capability_id="saves",
                action_id="install_ludusavi",
                urlopen_fn=_mock_urlopen,
            )
            self.assertTrue(fb_res["ok"])
            self.assertIn("winget install --id mtkennerly.ludusavi -e", tp_fallback.ps_scripts[0])
            self.assertEqual(len(requested_urls), 2)

            deployed_exe = lad / "Programs" / "Ludusavi" / "ludusavi.exe"
            self.assertTrue(deployed_exe.is_file())
            self.assertEqual(deployed_exe.read_bytes(), fake_exe_payload)

            self.assertFalse((up / "AllyCompanion").exists(), "setup must not leave an empty folder that backups never use")
            self.assertEqual(fb_res["updated_capability"]["state"], "ready")
            self.assertTrue(fb_res["updated_capability"]["details"]["ludusavi_installed"])

            # 3. Verify Zip-Slip archive and untrusted download domain are rejected
            bad_zip = io.BytesIO()
            with zipfile.ZipFile(bad_zip, "w") as bzf:
                bzf.writestr("../../ludusavi.exe", b"MZ_BAD")
            with self.assertRaises(SafetyViolationError):
                capabilities._extract_ludusavi_exe_from_zip_bytes(bad_zip.getvalue())

            with self.assertRaises(SafetyViolationError):
                capabilities._select_ludusavi_win64_asset({
                    "assets": [
                        {
                            "name": "ludusavi-v0.31.0-win64.zip",
                            "browser_download_url": "https://evil.example.org/ludusavi-v0.31.0-win64.zip",
                        }
                    ]
                })

    def test_phone_companion_enable_disable_and_sunshine_loopback_probe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg: dict[str, Any] = {"config_directory": tmp}
            en = capabilities.run_capability_setup_action(
                None,
                cfg,
                capability_id="phone_companion",
                action_id="enable_phone_companion",
                params={"extra_hosts": ["192.168.50.25"]},
            )
            self.assertTrue(en["ok"])
            self.assertEqual(en["updated_capability"]["state"], "ready")
            self.assertTrue((Path(tmp) / "tls" / "agent_cert.pem").is_file())

            dis = capabilities.run_capability_setup_action(
                None,
                cfg,
                capability_id="phone_companion",
                action_id="disable_phone_companion",
            )
            self.assertEqual(dis["updated_capability"]["state"], "needs_setup")

            # Ephemeral local TCP listener to test _probe_sunshine_tcp reachability
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.bind(("127.0.0.1", 0))
            srv.listen(2)
            ephemeral_port = srv.getsockname()[1]

            def _accept_once() -> None:
                try:
                    conn, _ = srv.accept()
                    conn.close()
                except OSError:
                    pass

            th = threading.Thread(target=_accept_once, daemon=True)
            th.start()
            try:
                tp = _LocalPythonTransport()
                probe_res = capabilities._probe_sunshine_tcp(
                    tp,
                    "127.0.0.1",
                    ports=(ephemeral_port,),
                    connect_timeout=1.5,
                )
                self.assertTrue(probe_res["reachable"])
                self.assertTrue(probe_res["ports"][str(ephemeral_port)])
            finally:
                srv.close()
                th.join(timeout=1.0)

    def test_mods_custom_dir_anticheat_guard_nxm_bridge_and_emulation_root_setup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clean_game = root / "Games" / "CelesteCustom"
            clean_game.mkdir(parents=True)
            ac_game = root / "Games" / "OnlineShooter"
            ac_game.mkdir(parents=True)
            (ac_game / "EasyAntiCheat_EOS.exe").write_bytes(b"MZ_EAC")

            emu_dir = root / "SDCard" / "Emulation"
            tp = _LocalPythonTransport()
            cfg = CompanionConfig()
            cfg.config_directory = str(root / "cfg")  # type: ignore[attr-defined]

            # Directory containing anti-cheat binary is blocked even when title is generic
            with self.assertRaises(SafetyViolationError):
                capabilities.run_capability_setup_action(
                    tp,
                    cfg,
                    capability_id="mods",
                    action_id="locate_custom_game_dir",
                    params={"name": "OnlineShooter", "install_dir": str(ac_game), "adapter": "generic"},
                )

            # Clean custom directory succeeds and unlocks mods capability
            ok_mod = capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="mods",
                action_id="locate_custom_game_dir",
                params={"name": "Celeste Custom", "install_dir": str(clean_game), "adapter": "celeste"},
            )
            self.assertTrue(ok_mod["ok"])
            self.assertEqual(ok_mod["updated_capability"]["state"], "ready")

            # Ancestor symlink/reparse directory above custom game folder is rejected
            junc_parent = root / "JunctionParent"
            os.symlink(str(root / "Games"), str(junc_parent), target_is_directory=True)
            with self.assertRaises(SafetyViolationError):
                capabilities.run_capability_setup_action(
                    tp,
                    cfg,
                    capability_id="mods",
                    action_id="locate_custom_game_dir",
                    params={
                        "name": "ThroughJunction",
                        "install_dir": str(junc_parent / "CelesteCustom"),
                        "adapter": "celeste",
                    },
                )

            # Live transport probe failure (non-zero exit code) fails closed with SafetyViolationError
            class _FailingProbeTransport:
                mode_name = "remote_ssh"
                target_label = "FailProbe"

                def probe(self) -> dict[str, Any]:
                    return {"ok": True}

                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    _ = (script, timeout)
                    return CommandResult(1, "", "PowerShell error")

                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    _ = (script, timeout)
                    return CommandResult(1, "", "Remote anti-cheat probe failed")

            with self.assertRaises(SafetyViolationError):
                capabilities.run_capability_setup_action(
                    _FailingProbeTransport(),
                    cfg,
                    capability_id="mods",
                    action_id="locate_custom_game_dir",
                    params={"name": "ProbeErrorGame", "install_dir": str(clean_game), "adapter": "generic"},
                )

            # Register and unregister nxm:// protocol handler
            nxm_on = capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="mods",
                action_id="register_nxm_bridge",
            )
            self.assertTrue(nxm_on["ok"])
            self.assertTrue(nxm_on["updated_capability"]["sub_capabilities"]["nexus"]["nxm_handler_registered"])

            nxm_off = capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="mods",
                action_id="register_nxm_bridge",
                params={"unregister": True},
            )
            self.assertTrue(nxm_off["ok"])

            # Custom emulation root initializes roms/ and saves/ folders and marks capability ready
            emu_res = capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="emulation",
                action_id="set_custom_emulation_root",
                params={"path": str(emu_dir), "create_dirs": True},
            )
            self.assertTrue(emu_res["ok"])
            self.assertTrue((emu_dir / "roms").is_dir())
            self.assertTrue((emu_dir / "saves").is_dir())
            self.assertEqual(emu_res["updated_capability"]["state"], "ready")

            guide_res = capabilities.run_capability_setup_action(
                None,
                cfg,
                capability_id="emulation",
                action_id="emudeck_installer_guide",
            )
            self.assertTrue(guide_res["ok"])
            self.assertIn("emudeck.com", guide_res["message"])


class TestHandheldMediaHub(unittest.TestCase):
    def _create_sample_media_tree(self, base: Path) -> dict[str, Any]:
        up = base / "Users" / "Player"
        steam_root = up / "Steam"
        steam_lib2 = base / "SDCard" / "SteamLibrary"
        (steam_root / "steamapps").mkdir(parents=True)
        (steam_lib2 / "steamapps").mkdir(parents=True)

        # Configure secondary library via libraryfolders.vdf
        vdf_text = (
            '"libraryfolders"\n{\n'
            f'\t"0"\n\t{{\n\t\t"path"\t"{steam_root.as_posix()}"\n\t}}\n'
            f'\t"1"\n\t{{\n\t\t"path"\t"{steam_lib2.as_posix()}"\n\t}}\n'
            "}\n"
        )
        (steam_root / "steamapps" / "libraryfolders.vdf").write_text(vdf_text, encoding="utf-8")

        # Put Cyberpunk 2077 manifest in primary library and Stardew Valley manifest in secondary library
        (steam_root / "steamapps" / "appmanifest_1091500.acf").write_text(
            '"AppState"\n{\n\t"appid"\t"1091500"\n\t"name"\t"Cyberpunk 2077"\n\t"installdir"\t"Cyberpunk 2077"\n}\n',
            encoding="utf-8",
        )
        (steam_lib2 / "steamapps" / "appmanifest_413150.acf").write_text(
            '"AppState"\n{\n\t"appid"\t"413150"\n\t"name"\t"Stardew Valley"\n\t"installdir"\t"Stardew Valley"\n}\n',
            encoding="utf-8",
        )

        steam_uid = "76561198444555666"
        sdv_shots = steam_root / "userdata" / steam_uid / "760" / "remote" / "413150" / "screenshots"
        sdv_thumbs = sdv_shots / "thumbnails"
        cp_shots = steam_root / "userdata" / steam_uid / "760" / "remote" / "1091500" / "screenshots"
        sdv_thumbs.mkdir(parents=True)
        cp_shots.mkdir(parents=True)

        png_bytes = b"\x89PNG\r\n\x1a\nSAMPLE_STARDEW_FARM_IMAGE"
        jpg_bytes = b"\xff\xd8\xff\xe0SAMPLE_CYBERPUNK_PHOTO"
        webp_bytes = b"RIFF\x18\x00\x00\x00WEBPVP8 SAMPLE_ONEDRIVE"
        mp4_bytes = b"\x00\x00\x00\x18ftypmp42SAMPLE_GAMEBAR_CLIP"

        f_sdv = sdv_shots / "20261218_farm.png"
        f_sdv.write_bytes(png_bytes)
        (sdv_thumbs / "20261218_farm.png").write_bytes(b"TINY_THUMB_IGNORED")

        f_cp = cp_shots / "20261219_nightcity.jpg"
        f_cp.write_bytes(jpg_bytes)

        # OneDrive-redirected Windows Screenshots via User Shell Folders GUID
        od_shots = up / "OneDrive" / "Pictures" / "Screenshots"
        od_shots.mkdir(parents=True)
        f_od = od_shots / "Screenshot_2026-12-20.webp"
        f_od.write_bytes(webp_bytes)

        # Game Bar Captures via User Shell Folders GUID
        gb_caps = up / "Videos" / "Captures"
        gb_caps.mkdir(parents=True)
        f_clip = gb_caps / "BossFight_2026-12-21.mp4"
        f_clip.write_bytes(mp4_bytes)

        # Set deterministic ordering (oldest -> newest)
        now = time.time()
        os.utime(f_sdv, (now - 400, now - 400))
        os.utime(f_cp, (now - 300, now - 300))
        os.utime(f_od, (now - 200, now - 200))
        os.utime(f_clip, (now - 100, now - 100))

        # Outside secret file + escaping symlink inside OneDrive Screenshots
        outside_dir = base / "OutsideSecrets"
        outside_dir.mkdir(parents=True)
        secret_img = outside_dir / "private_token.png"
        secret_img.write_bytes(b"\x89PNG\r\n\x1a\nOUTSIDE_SECRET")
        escape_link = od_shots / "escape_link.png"
        escape_link.symlink_to(secret_img)

        escape_subdir = od_shots / "linked_album"
        escape_subdir.symlink_to(outside_dir)

        shell_folders_json = json.dumps({
            "{B7BEDE81-DF94-4682-A7D8-57A52620B86F}": r"%USERPROFILE%\OneDrive\Pictures\Screenshots",
            "{EDC0FE71-98D8-4F4A-B920-C8DC133CB165}": r"%USERPROFILE%\Videos\Captures",
        })

        tp = _LocalPythonTransport(
            extra_env={
                "USERPROFILE": str(up),
                "ALLY_STEAM_PATH": str(steam_root),
                "ALLY_USER_SHELL_FOLDERS_JSON": shell_folders_json,
                "ALLY_SECONDARY_DRIVE": str(base / "SDCard"),
            }
        )
        return {
            "tp": tp,
            "steam_uid": steam_uid,
            "f_sdv": f_sdv,
            "f_cp": f_cp,
            "f_od": f_od,
            "f_clip": f_clip,
            "secret_img": secret_img,
            "escape_link": escape_link,
            "escape_subdir_file": escape_subdir / "private_token.png",
            "png_bytes": png_bytes,
        }

    def test_steam_acf_title_resolution_onedrive_shell_folders_and_zero_uid_leakage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._create_sample_media_tree(Path(tmp))
            tp = ctx["tp"]
            uid = ctx["steam_uid"]

            listing = media.list_handheld_media(tp, limit=60, kind="all")
            self.assertTrue(listing["ok"])
            # 4 valid items; Steam thumbnails/ duplicate and escaping symlinks are skipped
            self.assertEqual(listing["total_count"], 4)
            self.assertEqual(listing["screenshot_count"], 3)
            self.assertEqual(listing["clip_count"], 1)

            # Newest-first order
            filenames = [it["filename"] for it in listing["items"]]
            self.assertEqual(
                filenames,
                [
                    "BossFight_2026-12-21.mp4",
                    "Screenshot_2026-12-20.webp",
                    "20261219_nightcity.jpg",
                    "20261218_farm.png",
                ],
            )

            by_name = {it["filename"]: it for it in listing["items"]}
            self.assertEqual(by_name["20261218_farm.png"]["game_name"], "Stardew Valley")
            self.assertEqual(by_name["20261219_nightcity.jpg"]["game_name"], "Cyberpunk 2077")
            self.assertEqual(by_name["Screenshot_2026-12-20.webp"]["source_label"], "OneDrive Screenshots")

            # Verify local timezone offset on captured_at and zero Steam <uid> in user-facing labels
            for item in listing["items"]:
                self.assertRegex(item["captured_at"], r"[+-]\d{2}:\d{2}$")
                self.assertRegex(item["media_id"], r"^med_[0-9a-f]{20}$")
                for field in ("media_id", "title", "source_label", "game_name", "export_folder"):
                    self.assertNotIn(uid, str(item[field]))
            self.assertNotIn(uid, json.dumps(listing["sources"]))

            # With include_remote_paths=False, Steam <uid> appears nowhere in the serialized payload
            redacted_listing = media.list_handheld_media(tp, include_remote_paths=False)
            self.assertNotIn(uid, json.dumps(redacted_listing))

            clips_only = media.list_handheld_media(tp, kind="clip")
            self.assertEqual(clips_only["total_count"], 1)
            self.assertEqual(clips_only["items"][0]["filename"], "BossFight_2026-12-21.mp4")

    def test_win32_extended_path_helpers(self) -> None:
        win_ext = media.to_win32_extended_path(r"C:\Users\Player\Pictures\Screenshots\shot.png", os_name="nt")
        self.assertTrue(win_ext.startswith("\\\\?\\"))
        self.assertFalse(media.strip_win32_extended_path(win_ext).startswith("\\\\?\\"))

    def _many_shots(self, base: Path, count: int) -> tuple[Any, Path]:
        """A handheld with ``count`` screenshots, and a Pictures folder on this computer."""
        ctx = self._create_sample_media_tree(base)
        for n in range(count):
            shot = ctx["f_od"].parent / f"shot{n:03}.png"
            shot.write_bytes(b"\x89PNG" + str(n).encode() * 50)
            os.utime(shot, (1_700_000_000 + n, 1_700_000_000 + n))
        patcher = mock.patch.object(Path, "home", return_value=base)
        patcher.start()
        self.addCleanup(patcher.stop)
        return ctx["tp"], base / "Pictures" / "Saved"

    def test_every_capture_downloads_several_at_once_with_its_own_date(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp, dest = self._many_shots(Path(tmp), 12)
            real, guard, now, most = tp.download_file, threading.Lock(), [0], [0]

            def slow(*args: Any, **kwargs: Any) -> dict[str, Any]:
                with guard:
                    now[0] += 1
                    most[0] = max(most[0], now[0])
                try:
                    time.sleep(0.05)
                    return real(*args, **kwargs)
                finally:
                    with guard:
                        now[0] -= 1

            jobs = JobManager()
            with mock.patch.object(tp, "download_file", side_effect=slow):
                job = jobs.submit("x", lambda rep: media.export_media_to_local(
                    tp, dest_dir=dest, latest_count=media.EVERY_CAPTURE, progress=rep))
                self._finish(jobs, job.job_id)
            done = jobs.get(job.job_id)
            self.assertEqual((done.status, done.message), ("completed", "Saved 16 of 16"))
            self.assertEqual((done.result["exported_count"], done.result["stopped"]), (16, False))
            self.assertEqual(done.bytes_done, done.bytes_total)
            self.assertIn(most[0], (2, 3, 4))
            self.assertAlmostEqual(next(dest.rglob("shot007.png")).stat().st_mtime, 1_700_000_007, delta=1)
            again = media.export_media_to_local(tp, dest_dir=dest, latest_count=media.EVERY_CAPTURE)
            self.assertEqual((again["exported_count"], again["skipped_count"]), (0, 16))
            steam = media.export_media_to_local(tp, dest_dir=dest, latest_count=media.EVERY_CAPTURE, source="steam")
            self.assertEqual(steam["skipped_count"], 2)

    def _finish(self, jobs: JobManager, job_id: str) -> None:
        for _ in range(400):
            if jobs.get(job_id).status in ("completed", "failed", "cancelled"):
                return
            time.sleep(0.025)
        self.fail("the job did not end")

    def test_stopping_keeps_only_whole_captures_and_the_rest_come_next_time(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp, dest = self._many_shots(Path(tmp), 12)
            jobs, real, ids = JobManager(), tp.download_file, []

            def then_stop(*args: Any, **kwargs: Any) -> dict[str, Any]:
                out = real(*args, **kwargs)
                ids.append(1)
                if len(ids) == 5:
                    jobs.cancel(job.job_id)
                return out

            ready = threading.Event()

            def work(rep: Any) -> dict[str, Any]:
                ready.wait(5)
                return media.export_media_to_local(tp, dest_dir=dest, latest_count=100, progress=rep)

            with mock.patch.object(tp, "download_file", side_effect=then_stop):
                job = jobs.submit("x", work)
                ready.set()
                self._finish(jobs, job.job_id)
            out = jobs.get(job.job_id).result
            files = [p for p in dest.rglob("*") if p.is_file()]
            self.assertTrue(out["stopped"])
            self.assertLess(out["exported_count"], 16)
            self.assertEqual(len(files), out["exported_count"])
            self.assertEqual({r["sha256"] for r in out["exported"]}, {sha256_file(p) for p in files})
            rest = media.export_media_to_local(tp, dest_dir=dest, latest_count=100)
            self.assertEqual((rest["exported_count"], rest["skipped_count"]), (16 - len(files), len(files)))

    def test_one_dropped_connection_is_tried_again_and_a_full_disk_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tp, dest = self._many_shots(Path(tmp), 3)
            real, failed = tp.download_file, []

            def flaky(*args: Any, **kwargs: Any) -> dict[str, Any]:
                if not failed:
                    failed.append(1)
                    raise RuntimeError("Connection reset")
                return real(*args, **kwargs)

            with (
                mock.patch.object(media.shutil, "disk_usage", return_value=mock.Mock(free=1000)),
                self.assertRaisesRegex(SafetyViolationError, "Not enough free space"),
            ):
                media.export_media_to_local(tp, dest_dir=dest)
            self.assertEqual([p for p in dest.rglob("*") if p.is_file()], [])
            with mock.patch.object(media.time, "sleep"), mock.patch.object(tp, "download_file", side_effect=flaky):
                self.assertEqual(media.export_media_to_local(tp, dest_dir=dest)["exported_count"], 7)
            with mock.patch.object(media.shutil, "disk_usage", return_value=mock.Mock(free=1000)):
                self.assertEqual(media.export_media_to_local(tp, dest_dir=dest)["skipped_count"], 7)
            with (
                mock.patch.object(media.time, "sleep"),
                mock.patch.object(tp, "download_file", side_effect=RuntimeError("Connection reset")),
                self.assertRaisesRegex(RuntimeError, "Connection reset"),
            ):
                media.export_media_to_local(tp, dest_dir=dest.with_name("Other"))

    def test_names_that_differ_only_in_capitals_both_survive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pick, had = media._pick_export_target(
                Path(tmp), "boss.PNG", expected_bytes=1, expected_sha="0", taken={media._name_key(Path(tmp) / "Boss.png")}
            )
        self.assertEqual((pick.name, had), ("boss (2).PNG", False))

    def test_previews_come_in_one_trip_and_only_for_listed_screenshots(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._create_sample_media_tree(Path(tmp))
            tp = ctx["tp"]
            items = media.list_handheld_media(tp)["items"]
            shots = [it["media_id"] for it in items if it["kind"] == "screenshot"]
            clip = next(it["media_id"] for it in items if it["kind"] == "clip")
            stub = "\ndef _small_jpeg(raw, width):\n    return b'small' + raw[:4]\n"
            with (
                mock.patch.object(media, "_SMALL_JPEG_REMOTE", stub),
                mock.patch.object(tp, "run_python", wraps=tp.run_python) as trips,
            ):
                got = media.read_media_previews(tp, [*shots, clip, "med_ffffffffffffffffffff"])
            self.assertEqual(trips.call_count, 1)
            self.assertEqual(set(got), set(shots))
            farm = next(it["media_id"] for it in items if it["filename"] == "20261218_farm.png")
            self.assertEqual(base64.b64decode(got[farm]), b"small\x89PNG")
            for bad in ([], [str(ctx["secret_img"])], ["../x"], shots[:1] + ["med_1"], [f"med_{n:020x}" for n in range(25)]):
                with self.assertRaises(SafetyViolationError):
                    media.read_media_previews(tp, bad)

    @unittest.skipUnless(os.name == "nt", "Windows makes the small pictures")
    def test_windows_makes_a_small_jpeg(self) -> None:
        from ally_companion.web import demo_data

        raw = demo_data.demo_capture_png(next(c[0] for c in demo_data._CAPTURES if c[5] == "screenshot"))
        scope: dict[str, object] = {"os": os}
        exec(media._SMALL_JPEG_REMOTE, scope)  # noqa: S102
        small = scope["_small_jpeg"](raw, 200)  # type: ignore[operator]
        self.assertEqual((small[:2], small[-2:]), (b"\xff\xd8", b"\xff\xd9"))
        frame = small.index(b"\xff\xc0")
        self.assertEqual(int.from_bytes(small[frame + 7:frame + 9], "big"), 200)
        self.assertIsNone(scope["_small_jpeg"](b"not a picture", 200))  # type: ignore[operator]

    def test_read_media_thumbnail_bytes_blocks_traversal_symlink_escapes_and_non_images(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._create_sample_media_tree(Path(tmp))
            tp = ctx["tp"]

            raw, mime = media.read_media_thumbnail_bytes(tp, remote_path=str(ctx["f_sdv"]))
            self.assertEqual(mime, "image/png")
            self.assertEqual(raw, ctx["png_bytes"])

            # Also supports opaque media_id lookup without exposing filesystem paths
            listing = media.list_handheld_media(tp, include_remote_paths=False)
            sdv_id = next(it["media_id"] for it in listing["items"] if it["filename"] == "20261218_farm.png")
            raw_by_id, mime_by_id = media.read_media_thumbnail_bytes(tp, remote_path=sdv_id)
            self.assertEqual((raw_by_id, mime_by_id), (ctx["png_bytes"], "image/png"))

            # Block path traversal
            with self.assertRaises(SafetyViolationError):
                media.read_media_thumbnail_bytes(tp, remote_path=str(ctx["f_od"].parent / ".." / "outside.png"))

            # Block path outside canonical media roots
            with self.assertRaises(SafetyViolationError):
                media.read_media_thumbnail_bytes(tp, remote_path=str(ctx["secret_img"]))

            # Block file symlink escaping media root
            with self.assertRaises(SafetyViolationError):
                media.read_media_thumbnail_bytes(tp, remote_path=str(ctx["escape_link"]))

            # Block directory symlink escaping media root
            with self.assertRaises(SafetyViolationError):
                media.read_media_thumbnail_bytes(tp, remote_path=str(ctx["escape_subdir_file"]))

            # Block non-image extensions (.mp4 clip, .acf/.vdf)
            with self.assertRaises(SafetyViolationError):
                media.read_media_thumbnail_bytes(tp, remote_path=str(ctx["f_clip"]))

            # Block oversized image beyond caller max_bytes
            with self.assertRaises(SafetyViolationError):
                media.read_media_thumbnail_bytes(tp, remote_path=str(ctx["f_sdv"]), max_bytes=8)

            # Simulate OSError (with extended \\?\ prefix and numeric Steam <uid>) on opaque media_id thumbnail read
            uid_thumb = ctx["steam_uid"]

            class _ThumbErrorInjectTransport:
                def __init__(self, inner: object, stderr_mode: bool = False) -> None:
                    self._inner = inner
                    self._stderr_mode = stderr_mode

                def run_python(self, script: str, timeout: int = 30):
                    if self._stderr_mode:
                        from ally_companion.transport.base import CommandResult

                        raw_err = (
                            r"PermissionError: [Errno 13] Permission denied: "
                            r"'\\?\C:\Program Files (x86)\Steam\userdata\\"
                            + uid_thumb
                            + r"\760\remote\413150\screenshots\20261218_farm.png'"
                        )
                        return CommandResult(1, "", raw_err)
                    injected = script.replace(
                        'with open(ep, "rb") as fh:',
                        (
                            'raise PermissionError(r"[Errno 13] Permission denied: '
                            r"'\\?\C:\Program Files (x86)\Steam\userdata"
                            + "\\\\"
                            + uid_thumb
                            + r"\760\remote\413150\screenshots\20261218_farm.png'"
                            '");\n    with open(ep, "rb") as fh:'
                        ),
                    )
                    return self._inner.run_python(injected, timeout=timeout)

            for stderr_flag in (False, True):
                with self.assertRaises(SafetyViolationError) as thumb_err:
                    media.read_media_thumbnail_bytes(
                        _ThumbErrorInjectTransport(tp, stderr_mode=stderr_flag),  # type: ignore[arg-type]
                        remote_path=sdv_id,
                    )
                t_msg = str(thumb_err.exception)
                self.assertIn("<uid>", t_msg)
                self.assertNotIn(uid_thumb, t_msg)
                self.assertNotIn("\\\\?\\", t_msg)

    def test_export_media_to_local_verifies_sha256_skips_duplicates_and_rejects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            ctx = self._create_sample_media_tree(base)
            tp = ctx["tp"]
            home_patch = mock.patch.object(Path, "home", return_value=base)
            home_patch.start()
            self.addCleanup(home_patch.stop)
            export_dir = base / "Pictures" / "ExportedMedia"

            progress_events: list[tuple[int, int]] = []
            first = media.export_media_to_local(
                tp,
                dest_dir=export_dir,
                latest_count=10,
                progress=lambda done, tot: progress_events.append((done, tot)),
            )
            self.assertTrue(first["ok"])
            self.assertEqual(first["exported_count"], 4)
            self.assertEqual(first["skipped_count"], 0)
            self.assertGreater(len(progress_events), 0)

            sdv_local = export_dir / "Stardew Valley" / "20261218_farm.png"
            cp_local = export_dir / "Cyberpunk 2077" / "20261219_nightcity.jpg"
            od_local = export_dir / "Windows Screenshots" / "Screenshot_2026-12-20.webp"
            gb_local = export_dir / "Xbox Game Bar" / "BossFight_2026-12-21.mp4"
            for lp, src_p in (
                (sdv_local, ctx["f_sdv"]),
                (cp_local, ctx["f_cp"]),
                (od_local, ctx["f_od"]),
                (gb_local, ctx["f_clip"]),
            ):
                self.assertTrue(lp.is_file(), str(lp))
                self.assertEqual(sha256_file(lp), sha256_file(src_p))

            # Second run skips all 4 already-verified files with 0 bytes transferred
            second = media.export_media_to_local(tp, dest_dir=export_dir, latest_count=10)
            self.assertEqual(second["exported_count"], 0)
            self.assertEqual(second["skipped_count"], 4)
            self.assertEqual(second["total_bytes_transferred"], 0)

            # A local copy that differs (edited or damaged) is kept; ONLY that capture is saved again under a new name
            sdv_local.write_bytes(b"corrupted_partial_data")
            third = media.export_media_to_local(
                tp,
                dest_dir=export_dir,
                remote_paths=[str(ctx["f_sdv"]), str(ctx["f_cp"])],
            )
            self.assertEqual(third["exported_count"], 1)
            self.assertEqual(third["skipped_count"], 1)
            self.assertEqual(sdv_local.read_bytes(), b"corrupted_partial_data")
            self.assertEqual(
                sha256_file(sdv_local.with_name("20261218_farm (2).png")), sha256_file(ctx["f_sdv"])
            )

            # Escaping path in explicit remote_paths is rejected
            with self.assertRaises(SafetyViolationError):
                media.export_media_to_local(
                    tp,
                    dest_dir=export_dir,
                    remote_paths=[str(ctx["escape_link"])],
                )

            # Tampered transport download fails SHA-256 verification and cleans up partial file
            bad_export_dir = base / "Pictures" / "TamperedExport"
            tp.tamper_downloads = True
            with self.assertRaises(SafetyViolationError):
                media.export_media_to_local(
                    tp,
                    dest_dir=bad_export_dir,
                    remote_paths=[str(ctx["f_sdv"])],
                )
            self.assertFalse((bad_export_dir / "Stardew Valley" / "20261218_farm.png").exists())
            tp.tamper_downloads = False

            # Preflight hash OSError & TOCTOU reparse check on opaque media_id redact Steam userdata/<uid>
            uid = ctx["steam_uid"]
            listing_ids = media.list_handheld_media(tp, include_remote_paths=False)
            sdv_med_id = next(
                it["media_id"] for it in listing_ids["items"] if it["filename"] == "20261218_farm.png"
            )

            class _PreflightErrorInjectTransport:
                def __init__(self, inner: object, mode: str) -> None:
                    self._inner = inner
                    self._mode = mode

                def run_python(self, script: str, timeout: int = 60):
                    if self._mode == "hash_oserror":
                        injected = script.replace(
                            "digest = _sha256_ext(rp)",
                            'raise PermissionError(f"Access denied reading {rp}")',
                        )
                    else:
                        injected = script.replace(
                            "if getattr(st, \"st_file_attributes\", 0) & 0x400 or os.path.islink(ep):",
                            "if True:",
                        )
                    return self._inner.run_python(injected, timeout=timeout)

            for err_mode, expected_fragment in (
                ("hash_oserror", "Could not hash remote media file"),
                ("reparse_block", "This capture is a link to another place"),
            ):
                with self.assertRaises(SafetyViolationError) as pre_err:
                    media.export_media_to_local(
                        _PreflightErrorInjectTransport(tp, err_mode),  # type: ignore[arg-type]
                        dest_dir=base / "Pictures" / f"RedactedErr_{err_mode}",
                        remote_paths=[sdv_med_id],
                    )
                err_msg = str(pre_err.exception)
                self.assertIn(expected_fragment, err_msg)
                self.assertIn("<uid>", err_msg)
                self.assertNotIn(uid, err_msg)


class TestTravelReadinessCheck(unittest.TestCase):
    def test_loginusers_vdf_offline_ready_vs_missing_token_with_zero_pii_leakage(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            up = root / "Users" / "Player"
            steam_dir = up / "Steam"
            (steam_dir / "config").mkdir(parents=True)
            vault_dir = up / "AllyCompanion" / "SaveBackups"
            vault_dir.mkdir(parents=True)
            (vault_dir / "EmuDeckSaves_20261221_120000.zip").write_bytes(b"PK_RECENT_SAVE_ARCHIVE")

            secret_acct = "confidential_login_handle_42"
            secret_persona = "ConfidentialGamerPersona99"
            secret_steamid = "76561198012345678"

            vdf_ready = f'''"users"
{{
    "{secret_steamid}"
    {{
        "AccountName"        "{secret_acct}"
        "PersonaName"        "{secret_persona}"
        "RememberPassword"   "1"
        "WantsOfflineMode"   "1"
        "SkipOfflineModeWarning" "1"
        "MostRecent"         "1"
        "Timestamp"          "1734800000"
    }}
}}
'''
            (steam_dir / "config" / "loginusers.vdf").write_text(vdf_ready, encoding="utf-8")

            sim_ready = {
                "battery_percent": 79,
                "on_ac": True,
                "pbutton_all_hibernate": True,
                "rtcwake_dc": 0,
                "hibernate_available": True,
                "active_wake_timers": [],
                "volumes": [
                    {"letter": "C", "fs": "NTFS", "free_bytes": int(145.0 * 1024**3), "total_bytes": 1024 * 1024**3},
                    {"letter": "D", "fs": "NTFS", "free_bytes": int(220.0 * 1024**3), "total_bytes": 512 * 1024**3},
                ],
                "rustdesk_running": False,
            }
            tp = _LocalPythonTransport(
                extra_env={
                    "USERPROFILE": str(up),
                    "ALLY_STEAM_PATH": str(steam_dir),
                    "ALLY_TRAVEL_SIM_JSON": json.dumps(sim_ready),
                }
            )

            report = travel.run_travel_readiness_check(tp)
            self.assertTrue(report["ok"])
            self.assertEqual(report["overall_status"], "ready")
            self.assertEqual(report["score_passed"], 6)
            self.assertEqual(report["score_total"], 6)
            self.assertRegex(report["checked_at"], r"[+-]\d{2}:\d{2}$")

            # Assert zero AccountName / PersonaName / SteamID64 anywhere in report OR remote stdout!
            full_json = json.dumps(report)
            for forbidden in (secret_acct, secret_persona, secret_steamid):
                self.assertNotIn(forbidden, full_json)
                self.assertNotIn(forbidden, tp.python_stdouts[-1])

            by_id = {c["id"]: c for c in report["checks"]}
            # Battery Care 79% on AC is ready and explicitly notes ASUS 80% Battery Care Mode
            self.assertEqual(by_id["battery_charge"]["status"], "ready")
            self.assertTrue(by_id["battery_charge"]["metrics"]["battery_care_detected"])
            self.assertIn("80% Battery Care", by_id["battery_charge"]["detail"])
            self.assertEqual(by_id["steam_offline_token"]["status"], "ready")
            self.assertTrue(by_id["steam_offline_token"]["metrics"]["wants_offline_mode"])

            # Now flip RememberPassword to "0" and verify action_needed with zero PII
            vdf_no_token = vdf_ready.replace('"RememberPassword"   "1"', '"RememberPassword"   "0"')
            (steam_dir / "config" / "loginusers.vdf").write_text(vdf_no_token, encoding="utf-8")
            report2 = travel.run_travel_readiness_check(tp)
            self.assertEqual(report2["overall_status"], "action_needed")
            by_id2 = {c["id"]: c for c in report2["checks"]}
            self.assertEqual(by_id2["steam_offline_token"]["status"], "action_needed")
            for forbidden in (secret_acct, secret_persona, secret_steamid):
                self.assertNotIn(forbidden, json.dumps(report2))

    def test_wake_timer_low_c_space_stale_backup_and_running_remote_warnings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            up = root / "Users" / "Player"
            steam_dir = up / "Steam"
            dl_staging = steam_dir / "steamapps" / "downloading" / "1091500"
            dl_staging.mkdir(parents=True)
            (dl_staging / "chunk.patch").write_bytes(b"PATCH")

            vault_dir = up / "AllyCompanion" / "SaveBackups"
            vault_dir.mkdir(parents=True)
            stale_zip = vault_dir / "EmuDeckSaves_20261201_080000.zip"
            stale_zip.write_bytes(b"PK_OLD")
            old_ts = time.time() - (14 * 86400)
            os.utime(stale_zip, (old_ts, old_ts))

            sim_warn = {
                "battery_percent": 32,
                "on_ac": False,
                "pbutton_all_hibernate": True,
                "rtcwake_dc": 1,
                "hibernate_available": True,
                "active_wake_timers": [
                    r"Timer set by [SERVICE] \Device\HarddiskVolume3\Windows\System32\svchost.exe (SystemEventsBroker) -> NT TASK\Microsoft\Windows\UpdateOrchestrator\Universal Orchestrator Start (C:\Users\SampleUser\task)"
                ],
                "volumes": [
                    {"letter": "C", "fs": "NTFS", "free_bytes": int(11.4 * 1024**3), "total_bytes": 512 * 1024**3},
                ],
                "rustdesk_running": True,
            }
            tp = _LocalPythonTransport(
                extra_env={
                    "USERPROFILE": str(up),
                    "ALLY_STEAM_PATH": str(steam_dir),
                    "ALLY_TRAVEL_SIM_JSON": json.dumps(sim_warn),
                }
            )

            report = travel.run_travel_readiness_check(tp)
            self.assertEqual(report["overall_status"], "action_needed")
            self.assertNotIn("SampleUser", json.dumps(report))

            by_id = {c["id"]: c for c in report["checks"]}
            self.assertEqual(by_id["battery_charge"]["status"], "action_needed")
            self.assertEqual(by_id["bag_safe_sleep_guard"]["status"], "advisory")
            self.assertIn("Windows Update is set to wake it", by_id["bag_safe_sleep_guard"]["detail"])
            self.assertNotIn("svchost", by_id["bag_safe_sleep_guard"]["detail"])
            self.assertIn("UpdateOrchestrator", str(by_id["bag_safe_sleep_guard"]["metrics"]["active_wake_timers"]))
            self.assertEqual(by_id["storage_headroom"]["status"], "action_needed")
            self.assertIn("11.4 GiB", by_id["storage_headroom"]["detail"])
            self.assertEqual(by_id["save_backup_freshness"]["status"], "advisory")
            self.assertEqual(by_id["save_backup_freshness"]["quick_fix_action"], "run_save_backup")
            self.assertEqual(by_id["background_drain_guard"]["status"], "action_needed")
            self.assertEqual(by_id["background_drain_guard"]["quick_fix_action"], "stop_remote_desktop")

    def test_sleep_power_button_never_backed_up_and_midrange_battery_advisory(self) -> None:
        report = travel.evaluate_travel_readiness({
            "battery_percent": 58,
            "on_ac": False,
            "pbutton_all_hibernate": False,
            "rtcwake_dc": 0,
            "active_wake_timers": [],
            "volumes": [
                {"letter": "C", "fs": "NTFS", "free_bytes": int(80.0 * 1024**3), "total_bytes": 512 * 1024**3},
            ],
            "steam": {
                "steam_installed": True,
                "vdf_found": True,
                "user_count": 1,
                "most_recent_remember_password": True,
                "any_remember_password": True,
                "most_recent_wants_offline": False,
            },
            "latest_backup_epoch": 0.0,
            "rustdesk_running": False,
            "active_downloads": [],
        })
        by_id = {c["id"]: c for c in report["checks"]}
        self.assertEqual(by_id["battery_charge"]["status"], "advisory")
        self.assertEqual(by_id["bag_safe_sleep_guard"]["status"], "action_needed")
        self.assertEqual(
            by_id["bag_safe_sleep_guard"]["quick_fix_action"],
            "apply_preset:hibernate_on_power_button",
        )
        self.assertEqual(by_id["save_backup_freshness"]["status"], "advisory")
        self.assertEqual(by_id["save_backup_freshness"]["quick_fix_action"], "run_save_backup")

    def test_synced_capability_preferences_preserve_secret_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pc_dir = Path(tmp) / "pc_cfg"
            hh_dir = Path(tmp) / "hh_cfg"
            pc_dir.mkdir()
            hh_dir.mkdir()
            pc_cfg = CompanionConfig(
                mode="remote_ssh",
                host="192.168.50.10",
                ssh_key="~/.ssh/id_ed25519_ally_companion",
                nexus_api_key="PC_SECRET_KEY",
                mobile_enabled=True,
                active_device_id="ally-x",
            )
            hh_cfg = CompanionConfig(
                mode="local_handheld",
                nexus_api_key="HH_SECRET_KEY",
                mobile_enabled=False,
            )
            sync.record_local_mutation(
                pc_cfg,
                shared_settings_changes={
                    "hidden_features": ["remote_tailscale"],
                    "enabled_features": ["mods", "emulation"],
                    "custom_emulation_root": r"D:\Emulation",
                    "pc_streaming_host": "192.168.50.99",
                },
                config_directory=pc_dir,
                local_handheld=False,
                now_ms=4000,
            )
            sync.save_local_sync_state(
                sync.empty_sync_state(device_origin="local_handheld"),
                cfg=hh_cfg,
                config_directory=hh_dir,
                local_handheld=True,
            )
            tp = _LocalPythonTransport()
            res = sync.sync_bidirectional_state(
                tp,
                cfg=pc_cfg,
                config_directory=pc_dir,
                remote_config_dir_override=str(hh_dir),
            )
            self.assertTrue(res["ok"])
            hh_disk = json.loads((hh_dir / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(hh_disk["hidden_features"], ["remote_tailscale"])
            self.assertEqual(hh_disk["enabled_features"], ["emulation", "mods"])
            self.assertEqual(hh_disk["custom_emulation_root"], r"D:\Emulation")
            self.assertEqual(hh_disk["pc_streaming_host"], "192.168.50.99")
            self.assertEqual(hh_disk["mode"], "local_handheld")
            self.assertNotEqual(hh_disk.get("nexus_api_key"), "PC_SECRET_KEY")


class TestStagingHygieneAndNoPii(unittest.TestCase):
    def test_staged_files_contain_zero_pii_zero_banned_copy_and_zero_fstring_backslashes(self) -> None:
        def _from_hex(hex_str: str) -> str:
            return bytes.fromhex(hex_str).decode("ascii")

        banned_phrases = (
            _from_hex("6e6f6e2d746563686e6963616c"),
            _from_hex("6e6f6e746563686e6963616c"),
            _from_hex("6e6f74206b6e6f776c6564676561626c652061626f75742074656368"),
            _from_hex("666f7220626567696e6e657273"),
            _from_hex("6c617970656f706c65"),
            _from_hex("6c6179706572736f6e"),
        )

        self_path = Path(__file__).resolve()
        target_py_files = [
            Path(capabilities.__file__).resolve(),
            Path(media.__file__).resolve(),
            Path(travel.__file__).resolve(),
            self_path,
        ]
        checked_files = 0
        for py_file in target_py_files:
            checked_files += 1
            text = py_file.read_text(encoding="utf-8")
            if py_file.resolve() != self_path:
                low = text.lower()
                for phrase in banned_phrases:
                    self.assertNotIn(phrase, low, f"Disallowed phrase {phrase!r} found in {py_file}")

            # Ensure zero backslashes inside f-string {...} expressions for Python 3.10/3.11 compatibility
            import tokenize

            tok_stream = tokenize.generate_tokens(io.StringIO(text).readline)
            for tok in tok_stream:
                if tok.type == tokenize.STRING:
                    prefix_m = re.match(r"^([A-Za-z]+)", tok.string)
                    prefix = prefix_m.group(1).lower() if prefix_m else ""
                    if "f" in prefix:
                        for expr_m in re.finditer(r"(?<!\{)\{([^{}]+)\}", tok.string):
                            self.assertNotIn(
                                "\\",
                                expr_m.group(1),
                                f"Backslash inside f-string expression in {py_file}:{tok.start[0]}",
                            )

        self.assertGreaterEqual(checked_files, 4)

    def test_nxm_cli_end_to_end_and_prior_handler_preservation(self) -> None:
        from ally_companion import __main__ as cli_main

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = Path(tmp) / "cfg"
            prev_env = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(cfg_dir)
            try:
                tp = _LocalPythonTransport(ps_stdout='{"ok": true, "registered": true}')
                cfg = CompanionConfig()
                reg_res = capabilities.run_capability_setup_action(
                    tp,
                    cfg,
                    capability_id="mods",
                    action_id="register_nxm_bridge",
                )
                self.assertTrue(reg_res["ok"])
                reg_ps = tp.ps_scripts[-1]
                self.assertNotIn("cmd.exe /c", reg_ps)
                self.assertIn("AllyCompanionPrevCommand", reg_ps)
                self.assertIn('nxm "%1"', reg_ps)

                unreg_tp = _LocalPythonTransport(
                    ps_stdout='{"ok": true, "registered": false, "restored_previous": true}'
                )
                unreg_res = capabilities.run_capability_setup_action(
                    unreg_tp,
                    cfg,
                    capability_id="mods",
                    action_id="register_nxm_bridge",
                    params={"unregister": True},
                )
                self.assertTrue(unreg_res["ok"])
                self.assertIn("Restored previous", unreg_res["message"])
                self.assertIn("AllyCompanionPrevCommand", unreg_tp.ps_scripts[-1])

                # Invoke main(["nxm", ...]) directly
                sample_uri = "nxm://stardewvalley/mods/123/files/456?key=dl_tok_99&expires=1890000000"
                out_buf = io.StringIO()
                import contextlib

                with contextlib.redirect_stdout(out_buf):
                    rc = cli_main.main(["nxm", sample_uri])
                self.assertEqual(rc, 0)
                staged_payload = json.loads(out_buf.getvalue())
                self.assertTrue(staged_payload["ok"])
                self.assertEqual(staged_payload["domain"], "stardewvalley")
                self.assertEqual(staged_payload["mod_id"], 123)
                self.assertEqual(staged_payload["file_id"], 456)
                self.assertTrue(staged_payload["has_download_token"])

                # Also execute the exact `"<python>" "<__main__.py>" nxm "<uri>"` template written by register_nxm_bridge
                main_script = Path(cli_main.__file__).resolve()
                sub_proc = subprocess.run(
                    [sys.executable, str(main_script), "nxm", "nxm://cyberpunk2077/mods/4200/files/9901"],
                    capture_output=True,
                    text=True,
                    env={**os.environ, "ALLY_COMPANION_CONFIG_DIR": str(cfg_dir)},
                    timeout=90,
                    check=False,
                )
                self.assertEqual(sub_proc.returncode, 0, sub_proc.stderr)
                sub_parsed = json.loads(sub_proc.stdout)
                self.assertEqual(sub_parsed["domain"], "cyberpunk2077")
                self.assertEqual(sub_parsed["queued_count"], 2)

                queue_items = json.loads((cfg_dir / "nxm_queue.json").read_text(encoding="utf-8"))
                self.assertEqual(len(queue_items), 2)

                # Invalid scheme or malformed path exits with code 1
                err_buf = io.StringIO()
                with contextlib.redirect_stderr(err_buf):
                    bad_rc = cli_main.main(["nxm", "https://www.nexusmods.com/stardewvalley/mods/123"])
                self.assertEqual(bad_rc, 1)
                self.assertFalse(json.loads(err_buf.getvalue())["ok"])
            finally:
                if prev_env is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_env

    def test_install_ludusavi_zip_fallback_resolves_in_run_save_backup_without_path(self) -> None:
        from ally_companion.features import saves

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            up = root / "Users" / "Player"
            lad = up / "AppData" / "Local"
            vault = root / "SaveVault"
            lad.mkdir(parents=True)

            # Build an executable POSIX/Python shim stored as ludusavi.exe inside the GitHub .zip fallback
            shim_script = (
                f"#!{sys.executable}\n"
                "import json, sys\n"
                "print(json.dumps({'overall': {'totalGames': 1, 'totalBytes': 2048, 'processedGames': 1, 'processedBytes': 2048}, "
                "'games': {'Stardew Valley': {'decision': 'Processed', 'change': 'New', 'files': {'save.xml': {'bytes': 2048}}}}}))\n"
            ).encode()
            zbuf = io.BytesIO()
            with zipfile.ZipFile(zbuf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("ludusavi.exe", shim_script)
            zip_bytes = zbuf.getvalue()
            rel_json = json.dumps({
                "tag_name": "v0.31.0",
                "assets": [
                    {
                        "name": "ludusavi-v0.31.0-win64.zip",
                        "browser_download_url": "https://github.com/mtkennerly/ludusavi/releases/download/v0.31.0/ludusavi-v0.31.0-win64.zip",
                        "digest": f"sha256:{hashlib.sha256(zip_bytes).hexdigest()}",
                    }
                ],
            }).encode("utf-8")

            def _mock_urlopen(req: Any, timeout: float = 30.0) -> _FakeHttpResponse:
                _ = timeout
                url = req.full_url if hasattr(req, "full_url") else str(req)
                if url == capabilities.LUDUSAVI_GITHUB_LATEST_API:
                    return _FakeHttpResponse(rel_json)
                return _FakeHttpResponse(zip_bytes)

            # Restrict PATH so `shutil.which("ludusavi")` is guaranteed None
            clean_bin = root / "empty_bin"
            clean_bin.mkdir()
            tp = _LocalPythonTransport(
                ps_returncode=1,
                ps_stderr="winget unavailable",
                extra_env={
                    "USERPROFILE": str(up),
                    "LOCALAPPDATA": str(lad),
                    "ProgramFiles": str(root / "NoProgramFiles"),
                    "PATH": str(clean_bin),
                },
            )
            cfg = CompanionConfig(data_root=str(vault))
            cfg.config_directory = str(root / "cfg")  # type: ignore[attr-defined]

            inst = capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="saves",
                action_id="install_ludusavi",
                urlopen_fn=_mock_urlopen,
            )
            self.assertTrue(inst["ok"])
            self.assertEqual(inst["updated_capability"]["state"], "ready")
            exe_path = lad / "Programs" / "Ludusavi" / "ludusavi.exe"
            self.assertTrue(exe_path.is_file())
            exe_path.chmod(0o755)

            class _ShebangExeShimTransport(_LocalPythonTransport):
                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    if os.name == "nt":
                        shebang_hook = (
                            "import os as _sb_os, subprocess as _sb_sp, sys as _sb_sys\n"
                            "_orig_sb_run = _sb_sp.run\n"
                            "def _sb_run(args, *a, **kw):\n"
                            "    if isinstance(args, (list, tuple)) and args and str(args[0]).lower().endswith('.exe') and _sb_os.path.isfile(args[0]):\n"
                            "        with open(args[0], 'rb') as _fh:\n"
                            "            _hdr = _fh.read(2)\n"
                            "        if _hdr == b'#!':\n"
                            "            args = [_sb_sys.executable, str(args[0]), *[str(x) for x in args[1:]]]\n"
                            "    return _orig_sb_run(args, *a, **kw)\n"
                            "_sb_sp.run = _sb_run\n"
                        )
                        script = shebang_hook + script
                    return super().run_python(script, timeout=timeout)

            tp_ready = _ShebangExeShimTransport(
                ps_returncode=0,
                ps_stdout="explorer",
                extra_env=tp.extra_env,
            )
            bak_out = saves.run_save_backup(
                tp_ready,
                dry_run=True,
                preferred_data_root=str(vault),
            )
            self.assertTrue(bak_out["ok"], bak_out)
            self.assertEqual(bak_out["engine"], "ludusavi")
            self.assertEqual(bak_out["games_summary"]["total_games"], 1)

    def test_custom_emulation_root_negative_checks_and_cross_module_propagation(self) -> None:
        from ally_companion.features import emudeck, saves, transfers

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            up = root / "Users" / "Player"
            up.mkdir(parents=True)
            blocker_file = root / "not_a_dir.bin"
            blocker_file.write_bytes(b"FILE")

            tp = _LocalPythonTransport(
                ps_stdout="explorer",
                extra_env={
                    "USERPROFILE": str(up),
                    "APPDATA": str(up / "AppData" / "Roaming"),
                    "LOCALAPPDATA": str(up / "AppData" / "Local"),
                    "PATH": str(root / "empty_bin"),
                },
            )
            cfg = CompanionConfig(data_root=str(root / "CompanionVault"))
            cfg.config_directory = str(root / "cfg")  # type: ignore[attr-defined]

            # 1a. Uncreatable path (<regular_file>/Emulation with create_dirs=True) MUST raise SafetyViolationError
            with self.assertRaises(SafetyViolationError):
                capabilities.run_capability_setup_action(
                    tp,
                    cfg,
                    capability_id="emulation",
                    action_id="set_custom_emulation_root",
                    params={"path": str(blocker_file / "Emulation"), "create_dirs": True},
                )
            self.assertEqual(cfg.custom_emulation_root, "")

            # 1b. Non-existent folder with create_dirs=False MUST raise SafetyViolationError
            missing_emu = root / "MissingDrive" / "Retro"
            with self.assertRaises(SafetyViolationError):
                capabilities.run_capability_setup_action(
                    tp,
                    cfg,
                    capability_id="emulation",
                    action_id="set_custom_emulation_root",
                    params={"path": str(missing_emu), "create_dirs": False},
                )

            # 1c. Even if config carries a stale non-existent custom_emulation_root, inspect_capabilities stays needs_setup
            stale_cfg = CompanionConfig(
                custom_emulation_root=str(missing_emu),
                enabled_features=["emulation"],
            )
            stale_caps = capabilities.inspect_capabilities(tp, stale_cfg)
            self.assertEqual(stale_caps["capabilities"]["emulation"]["state"], "needs_setup")

            # 2. Valid populated non-default custom root propagates to transfers, emudeck audit, and save backup
            custom_retro = root / "CustomRetro"
            (custom_retro / "roms" / "snes").mkdir(parents=True)
            (custom_retro / "saves" / "retroarch").mkdir(parents=True)
            (custom_retro / "roms" / "snes" / "Chrono.sfc").write_bytes(b"SFC_ROM_DATA")
            (custom_retro / "saves" / "retroarch" / "Chrono.srm").write_bytes(b"SRM_SAVE_DATA")

            ok_emu = capabilities.run_capability_setup_action(
                tp,
                cfg,
                capability_id="emulation",
                action_id="set_custom_emulation_root",
                params={"path": str(custom_retro), "create_dirs": False},
            )
            self.assertTrue(ok_emu["ok"])
            self.assertEqual(ok_emu["updated_capability"]["state"], "ready")

            tr_roots = transfers.list_transfer_roots(tp, preferred_data_root=cfg.data_root)
            by_id = {r["id"]: r for r in tr_roots["roots"]}
            self.assertIn("emulation_roms", by_id)
            self.assertEqual(by_id["emulation_roms"]["path"], str(custom_retro / "roms"))

            emu_audit = emudeck.audit_emudeck(tp, preferred_data_root=cfg.data_root)
            self.assertEqual(emu_audit["total_roms"], 1)
            self.assertIn(str(custom_retro), emu_audit["emulation_roots"])

            save_prev = saves.run_save_backup(
                tp,
                dry_run=True,
                preferred_data_root=cfg.data_root,
                force_native=True,
            )
            self.assertTrue(save_prev["ok"], save_prev)
            self.assertIsNotNone(save_prev["emudeck"])
            self.assertEqual(save_prev["emudeck"]["files"], 1)

    def test_media_unc_extended_prefix_stripping_under_ntpath_normcase(self) -> None:
        import ntpath

        self.assertEqual(
            media.strip_win32_extended_path(r"\\?\UNC\NAS\Share\Screenshots\shot1.png"),
            r"\\NAS\Share\Screenshots\shot1.png",
        )
        self.assertEqual(
            media.strip_win32_extended_path(ntpath.normcase(r"\\?\UNC\NAS\Share\Screenshots\shot1.png")),
            r"\\nas\share\screenshots\shot1.png",
        )

        # Execute media._MEDIA_DISCOVERY_REMOTE_CORE's _is_contained_in_real_root with os.path bound to ntpath
        ns: dict[str, Any] = {}
        exec(compile(media._MEDIA_DISCOVERY_REMOTE_CORE, "<media_core>", "exec"), ns)  # noqa: S102
        fake_os = type(
            "_WinOsShim",
            (),
            {
                "name": "nt",
                "path": type(
                    "_WinPathShim",
                    (),
                    {
                        "abspath": staticmethod(ntpath.abspath),
                        "normcase": staticmethod(ntpath.normcase),
                        "commonpath": staticmethod(ntpath.commonpath),
                        "realpath": staticmethod(lambda p: p),
                    },
                )(),
            },
        )()
        ns["os"] = fake_os
        strip_fn = ns["_strip_ext_path"]
        contained_fn = ns["_is_contained_in_real_root"]

        real_root = ntpath.normcase(strip_fn(r"\\?\UNC\NAS\Share\Screenshots"))
        self.assertEqual(real_root, r"\\nas\share\screenshots")
        self.assertTrue(
            contained_fn(real_root, r"\\?\UNC\NAS\Share\Screenshots\2026\shot1.png")
        )
        self.assertFalse(
            contained_fn(real_root, r"\\?\UNC\NAS\Share\OtherFolder\shot1.png")
        )


if __name__ == "__main__":
    unittest.main()
