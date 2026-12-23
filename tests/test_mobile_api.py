"""End-to-end HTTPS tests for Mode A (handheld), Mode B (bridge), locks, SSE, CLI, and PS1 scripts."""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import os
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import zipfile
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

import ally_companion

_LOCAL_PKG = str(_LOCAL_SRC / "ally_companion")
if (_LOCAL_SRC / "ally_companion").is_dir() and _LOCAL_PKG not in ally_companion.__path__:
    ally_companion.__path__.insert(0, _LOCAL_PKG)

from ally_companion.agent import (
    run_agent_cli,
    run_bridge_cli,
    run_devices_cli,
    run_pair_mobile_cli,
)
from ally_companion.api.auth import sign_canonical_ed25519
from ally_companion.api.server import create_mobile_server
from ally_companion.api.tls import compute_spki_sha256_b64url, rotate_tls_identity
from ally_companion.config import CompanionConfig
from ally_companion.locks import OperationLockManager
from ally_companion.safety import sha256_file
from ally_companion.transport.base import CommandResult

STAGED_ROOT = Path(__file__).resolve().parents[1]


class _PosixHandheldTransport:
    """Executes real Python scripts and file transfers inside a sandboxed POSIX handheld tree."""

    mode_name = "local_handheld"
    target_label = "Sandbox Handheld"

    def __init__(self, root: Path, *, online: bool = True, steam_running: bool = False) -> None:
        self.root = root
        self.online = online
        self.steam_running = steam_running
        self.fail_sd_preflight = False
        self.fail_format_volume = False
        self.sd_is_admin = True
        self.format_volume_calls = 0
        self.user_profile = root / "Users" / "Player"
        self.backup_root = root / "AllyCompanion"
        self.emu_root = root / "Emulation"
        self.steam_root = root / "Steam"
        self.sd_steam_root = root / "SD_SteamLibrary"
        self.xbox_root = root / "XboxGames"

        stardew_dir = self.steam_root / "steamapps" / "common" / "Stardew Valley"
        apex_dir = self.steam_root / "steamapps" / "common" / "Apex Legends" / "EasyAntiCheat"
        halo_dir = self.xbox_root / "Halo Infinite"
        save_src = self.user_profile / "AppData" / "Roaming" / "StardewValley" / "Saves" / "Farm_1"
        for d in (
            self.user_profile / "Downloads",
            self.user_profile / "Pictures" / "Screenshots",
            self.backup_root / "Inbox",
            self.backup_root / "Saves",
            self.emu_root / "roms",
            self.emu_root / "saves" / "gba",
            stardew_dir,
            self.sd_steam_root,
            apex_dir,
            halo_dir,
            save_src,
        ):
            d.mkdir(parents=True, exist_ok=True)

        (stardew_dir / "Stardew Valley.dll").write_bytes(b"stardew-binary-payload" * 32)
        (apex_dir / "EasyAntiCheat.exe").write_bytes(b"eac-binary")
        (halo_dir / "HaloInfinite.exe").write_bytes(b"xbox-ntfs-binary")
        (save_src / "Farm_1_SaveGameInfo").write_text("<SaveGame/>", encoding="utf-8")
        (self.emu_root / "saves" / "gba" / "minish.srm").write_bytes(b"gba-save-state")

        acf_path = self.steam_root / "steamapps" / "appmanifest_413150.acf"
        acf_path.write_text(
            '"AppState"\n{\n\t"appid"\t\t"413150"\n\t"name"\t\t"Stardew Valley"\n'
            '\t"installdir"\t\t"Stardew Valley"\n\t"SizeOnDisk"\t\t"704"\n}\n',
            encoding="utf-8",
        )
        acf_ac_path = self.steam_root / "steamapps" / "appmanifest_999999.acf"
        acf_ac_path.write_text(
            '"AppState"\n{\n\t"appid"\t\t"999999"\n\t"name"\t\t"Apex Legends"\n'
            '\t"installdir"\t\t"Apex Legends"\n\t"SizeOnDisk"\t\t"1024"\n}\n',
            encoding="utf-8",
        )
        vdf_path = self.steam_root / "steamapps" / "libraryfolders.vdf"
        vdf_path.write_text(
            f'"libraryfolders"\n{{\n\t"0"\n\t{{\n\t\t"path"\t\t"{self.steam_root}"\n'
            '\t\t"apps"\n\t\t{\n\t\t\t"413150"\t\t"704"\n\t\t}\n\t}\n}\n',
            encoding="utf-8",
        )

    def probe(self) -> dict:
        if not self.online:
            return {"ok": False, "message": "Handheld is hibernating."}
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        if "Format-Volume" in script:
            self.format_volume_calls += 1
            if self.fail_format_volume:
                return CommandResult(1, "", "Format-Volume: Simulated SD controller write error.")
            return CommandResult(
                0,
                json.dumps(
                    {
                        "ok": True,
                        "drive_letter": "D",
                        "fs": "NTFS",
                        "label": "AllySD",
                        "free_bytes": 60 * 1024**3,
                        "total_bytes": 128 * 1024**3,
                    }
                ),
                "",
            )
        if "Get-Partition" in script and "Get-Volume" in script:
            if self.fail_sd_preflight:
                return CommandResult(1, "", "PowerShell Storage WMI provider timed out.")
            procs_list = [{"name": "explorer", "path": r"C:\Windows\explorer.exe"}]
            if self.steam_running:
                procs_list.append({"name": "steam", "path": r"C:\Program Files (x86)\Steam\steam.exe"})
            return CommandResult(
                0,
                json.dumps(
                    {
                        "is_admin": self.sd_is_admin,
                        "on_ac": True,
                        "system_drive": "C",
                        "user_profile": str(self.user_profile),
                        "target": {
                            "exists": True,
                            "letter": "D",
                            "label": "SD",
                            "fs": "exFAT",
                            "health": "Healthy",
                            "drive_type": "Removable",
                            "size_bytes": 128 * 1024**3,
                            "total_bytes": 128 * 1024**3,
                            "volume_serial": "1A2B3C4D",
                            "partition_number": 1,
                            "free_bytes": 128 * 1024**3,
                            "disk_number": 1,
                            "bus_type": "SD",
                            "media_type": "Unspecified",
                            "is_boot": False,
                            "is_system": False,
                            "is_readonly": False,
                            "is_offline": False,
                            "is_efi": False,
                            "gpt_type": "",
                            "has_pagefile": False,
                            "is_os_volume": False,
                        },
                        "volumes": [
                            {
                                "letter": "C",
                                "fs": "NTFS",
                                "label": "OS",
                                "free_bytes": 80 * 1024**3,
                                "total_bytes": 512 * 1024**3,
                            },
                            {
                                "letter": "D",
                                "fs": "exFAT",
                                "label": "SD",
                                "free_bytes": 128 * 1024**3,
                                "total_bytes": 128 * 1024**3,
                            },
                        ],
                        "processes": procs_list,
                    }
                ),
                "",
            )
        if "Get-Process" in script:
            procs = "explorer,steam" if self.steam_running else "explorer"
            return CommandResult(0, procs, "")
        if "Win32_ComputerSystem" in script:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "manufacturer": "ASUSTeK COMPUTER INC.",
                        "model": "ROG Ally X RC72LA_RC72LA",
                        "system_family": "ROG Ally",
                        "total_ram_gb": 24.0,
                        "os_caption": "Windows 11 Home",
                        "os_build": "26200",
                    }
                ),
                "",
            )
        if "all_schemes_hibernate" in script:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "is_admin": True,
                        "fast_startup_enabled": False,
                        "all_schemes_hibernate": True,
                        "has_backup": True,
                        "scheme_count": 4,
                    }
                ),
                "",
            )
        if "AllyCompanionLaunch_" in script or "Start-Process" in script:
            return CommandResult(
                0,
                json.dumps({"ok": True, "app_id": "moonlight", "launched": "Moonlight.exe"}),
                "",
            )
        return CommandResult(0, "Preset updated cleanly.", "")

    def _env_payload(self) -> dict:
        return {
            "username": "Player",
            "user_profile": str(self.user_profile),
            "steam_path": str(self.steam_root),
            "steam_libraries": [str(self.steam_root), str(self.sd_steam_root)],
            "xbox_roots": [str(self.xbox_root)],
            "epic_roots": [],
            "gog_roots": [],
            "emulation_roots": [str(self.emu_root)],
            "volumes": [
                {
                    "letter": "C",
                    "root": str(self.root),
                    "fs": "NTFS",
                    "label": "OS",
                    "free_bytes": 80 * 1024**3,
                    "total_bytes": 512 * 1024**3,
                },
                {
                    "letter": "D",
                    "root": str(self.sd_steam_root),
                    "fs": "exFAT",
                    "label": "SD",
                    "free_bytes": 60 * 1024**3,
                    "total_bytes": 128 * 1024**3,
                },
            ],
        }

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        env_data = self._env_payload()
        if "probe_hardware_and_diagnostics" in script:
            return CommandResult(
                0,
                json.dumps(
                    {
                        "hardware": {
                            "manufacturer": "ASUSTeK COMPUTER INC.",
                            "model": "ROG Ally X RC72LA_RC72LA",
                            "total_ram_gb": 24.0,
                            "os_caption": "Windows 11 Home",
                            "os_build": "26200",
                        },
                        "environment": env_data,
                        "system": {
                            "battery_percent": 88,
                            "on_ac": True,
                            "defender_enabled": True,
                            "realtime_protection": True,
                            "bios_version": "RC72LA.313",
                            "gpu_name": "AMD Radeon Graphics",
                            "gpu_driver_version": "32.0.12011.1001",
                            "smart_app_control": "off",
                        },
                        "presets_current": {"all_schemes_hibernate": True, "fast_startup_enabled": False},
                        "games": [
                            {
                                "store": "steam",
                                "id": "413150",
                                "name": "Stardew Valley",
                                "drive": "C",
                                "library": str(self.steam_root),
                                "installdir": "Stardew Valley",
                                "install_dir": str(
                                    self.steam_root / "steamapps" / "common" / "Stardew Valley"
                                ),
                                "size_bytes": 704,
                            },
                            {
                                "store": "steam",
                                "id": "999999",
                                "name": "Apex Legends",
                                "drive": "C",
                                "library": str(self.steam_root),
                                "installdir": "Apex Legends",
                                "install_dir": str(
                                    self.steam_root / "steamapps" / "common" / "Apex Legends"
                                ),
                                "size_bytes": 1024,
                            },
                        ],
                        "streaming_detected": {"moonlight": True, "es_de": True},
                    }
                ),
                "",
            )
        if '"volumes": vols' in script and "probe_volumes_fallback" in script:
            if "_ALLY_CUSTOM_EMU_ROOT = " in script:
                raw_cemu = script.split("_ALLY_CUSTOM_EMU_ROOT = ", 1)[1].splitlines()[0]
                cemu_val = json.loads(raw_cemu)
                if cemu_val and os.path.isdir(cemu_val) and cemu_val not in env_data["emulation_roots"]:
                    env_data["emulation_roots"] = [cemu_val, *env_data["emulation_roots"]]
            return CommandResult(0, json.dumps(env_data), "")

        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["USERPROFILE"] = str(self.user_profile)
        env["APPDATA"] = str(self.user_profile / "AppData" / "Roaming")
        env["LOCALAPPDATA"] = str(self.user_profile / "AppData" / "Local")
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-u", "-"],
            input=script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=timeout,
            check=False,
        )
        return CommandResult(proc.returncode, proc.stdout, proc.stderr)

    def upload_file(self, local_path: str | Path, remote_win_path: str, **kwargs) -> dict:
        src, dst = Path(local_path), Path(remote_win_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}

    def download_file(self, remote_win_path: str, local_path: str | Path, **kwargs) -> dict:
        src, dst = Path(remote_win_path), Path(local_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}


class _PinnedMobileClient:
    """Test HTTPS client enforcing TOFU SPKI pinning and per-request Ed25519 signing."""

    def __init__(self, port: int, expected_spki: str) -> None:
        self.port = port
        self.expected_spki = expected_spki
        self.sk = Ed25519PrivateKey.generate()
        pub_raw = self.sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.pub_b64 = base64.urlsafe_b64encode(pub_raw).rstrip(b"=").decode("ascii")
        self.client_id = ""
        self.confirm_sk = Ed25519PrivateKey.generate()
        confirm_raw = self.confirm_sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.confirm_pub_b64 = base64.b64encode(confirm_raw).decode("ascii")

    def _connect_verified(self) -> http.client.HTTPSConnection:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=10)
        conn.connect()
        der_cert = conn.sock.getpeercert(binary_form=True)
        assert der_cert is not None
        pem_cert = x509.load_der_x509_certificate(der_cert).public_bytes(Encoding.PEM)
        actual_spki = compute_spki_sha256_b64url(pem_cert)
        if actual_spki != self.expected_spki:
            conn.close()
            raise ssl.SSLCertVerificationError(
                f"SPKI pin mismatch: expected {self.expected_spki}, got {actual_spki}"
            )
        return conn

    def pair(self, pairing_token: str, *, name: str = "Test iPhone") -> dict:
        body = json.dumps(
            {
                "pairing_token": pairing_token,
                "client_name": name,
                "platform": "ios",
                "ed25519_pubkey_b64": self.pub_b64,
                "confirm_public_key": self.confirm_pub_b64,
            }
        ).encode("utf-8")
        conn = self._connect_verified()
        try:
            conn.request(
                "POST",
                "/api/v1/pair/complete",
                body=body,
                headers={"Content-Type": "application/json"},
            )
            resp = conn.getresponse()
            data = json.loads(resp.read().decode("utf-8"))
            if resp.status != 200:
                raise AssertionError(f"Pairing failed ({resp.status}): {data}")
            self.client_id = data["client_id"]
            return data
        finally:
            conn.close()

    def request_json(
        self,
        method: str,
        path_and_query: str,
        payload: dict | None = None,
        *,
        confirmed: bool = False,
        signed: bool = True,
    ) -> tuple[int, dict]:
        body = json.dumps(payload).encode("utf-8") if payload is not None else b""
        headers: dict[str, str] = {}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if signed:
            ts_ms = int(time.time() * 1000)
            nonce = secrets.token_hex(16)
            sig, confirm_sig = (
                sign_canonical_ed25519(
                    key,
                    method=method,
                    raw_path_and_query=path_and_query,
                    timestamp_ms=ts_ms,
                    nonce=nonce,
                    body=body,
                    user_confirmed=confirmed,
                )
                for key in (self.sk, self.confirm_sk)
            )
            if confirmed:
                headers["X-Ally-Confirm-Signature"] = confirm_sig
            headers.update(
                {
                    "X-Ally-Client-Id": self.client_id,
                    "X-Ally-Timestamp": str(ts_ms),
                    "X-Ally-Nonce": nonce,
                    "X-Ally-Signature": sig,
                }
            )
        if confirmed:
            headers["X-Ally-User-Confirmed"] = "true"

        conn = self._connect_verified()
        try:
            conn.request(method, path_and_query, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
        finally:
            conn.close()

    def request_raw(self, method: str, path_and_query: str) -> tuple[int, bytes]:
        ts_ms = int(time.time() * 1000)
        nonce = secrets.token_hex(16)
        sig = sign_canonical_ed25519(
            self.sk,
            method=method,
            raw_path_and_query=path_and_query,
            timestamp_ms=ts_ms,
            nonce=nonce,
            body=b"",
        )
        headers = {
            "X-Ally-Client-Id": self.client_id,
            "X-Ally-Timestamp": str(ts_ms),
            "X-Ally-Nonce": nonce,
            "X-Ally-Signature": sig,
        }
        conn = self._connect_verified()
        try:
            conn.request(method, path_and_query, body=b"", headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.read()
        finally:
            conn.close()

    def put_chunk(self, upload_id: str, index: int, chunk: bytes) -> tuple[int, dict]:
        path_q = f"/api/v1/transfers/uploads/{upload_id}/chunks/{index}"
        ts_ms = int(time.time() * 1000)
        nonce = secrets.token_hex(16)
        sig = sign_canonical_ed25519(
            self.sk,
            method="PUT",
            raw_path_and_query=path_q,
            timestamp_ms=ts_ms,
            nonce=nonce,
            body=chunk,
        )
        headers = {
            "Content-Type": "application/octet-stream",
            "X-Chunk-Sha256": hashlib.sha256(chunk).hexdigest(),
            "X-Ally-Client-Id": self.client_id,
            "X-Ally-Timestamp": str(ts_ms),
            "X-Ally-Nonce": nonce,
            "X-Ally-Signature": sig,
        }
        conn = self._connect_verified()
        try:
            conn.request("PUT", path_q, body=chunk, headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()


def _build_fomod_zip_bytes() -> bytes:
    xml = """<config xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <moduleName>SampleMod</moduleName>
  <installSteps order="Explicit">
    <installStep name="Edition">
      <optionalFileGroups order="Explicit">
        <group name="Preset" type="SelectExactlyOne">
          <plugins order="Explicit">
            <plugin name="Balanced">
              <description>Balanced handheld settings</description>
              <files><file source="opt_a/manifest.json" destination="SampleMod/manifest.json"/></files>
              <typeDescriptor><type name="Recommended"/></typeDescriptor>
            </plugin>
            <plugin name="Ultra">
              <description>High quality settings</description>
              <files><file source="opt_b/manifest.json" destination="SampleMod/manifest.json"/></files>
              <typeDescriptor><type name="Optional"/></typeDescriptor>
            </plugin>
          </plugins>
        </group>
      </optionalFileGroups>
    </installStep>
  </installSteps>
</config>"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("fomod/ModuleConfig.xml", xml)
        zf.writestr("opt_a/manifest.json", '{"Name":"SampleMod","Version":"1.0.0","Edition":"Balanced"}')
        zf.writestr("opt_b/manifest.json", '{"Name":"SampleMod","Version":"1.0.0","Edition":"Ultra"}')
    return buf.getvalue()


class TestMobileApiEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self._cfg_tmp = tempfile.TemporaryDirectory()
        self._prev_cfg_env = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
        os.environ["ALLY_COMPANION_CONFIG_DIR"] = self._cfg_tmp.name

    def tearDown(self) -> None:
        if self._prev_cfg_env is None:
            os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
        else:
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = self._prev_cfg_env
        self._cfg_tmp.cleanup()

    def _wait_for_job(self, client: _PinnedMobileClient, job_id: str, timeout_s: float = 10.0) -> dict:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            st, data = client.request_json("GET", f"/api/v1/jobs/{job_id}")
            self.assertEqual(st, 200)
            if data["status"] in ("completed", "failed", "cancelled"):
                return data
            time.sleep(0.05)
        raise AssertionError(f"Job {job_id} did not finish within {timeout_s}s")

    def test_mode_a_handheld_full_api_locks_fomod_sd_ntfs_power_sse_and_revocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tx = _PosixHandheldTransport(root / "handheld")
            shared_lock = OperationLockManager(lock_path=root / "operation.lock")
            power_fired: list[tuple[str, float]] = []

            cfg = CompanionConfig(mode="local_handheld", data_root=str(tx.backup_root))
            server, state = create_mobile_server(
                role="handheld",
                bind_host="127.0.0.1",
                port=0,
                cfg=cfg,
                device_name="ROG Ally X",
                tls_dir=root / "tls",
                devices_path=root / "paired_devices.json",
                lock_manager=shared_lock,
                transport_override=tx,
                power_delay_seconds=0.25,
                heartbeat_interval_seconds=0.3,
                power_action_hook=lambda act, _tx: power_fired.append((act, time.monotonic())),
            )
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()

            try:
                sess = state.pairing_manager.start_pairing(
                    spki_sha256_b64url=state.tls_identity.spki_sha256_b64url,
                    endpoints=[f"https://127.0.0.1:{state.port}"],
                )

                # Mismatched SPKI pin is rejected by pinned client
                wrong_pin_client = _PinnedMobileClient(state.port, "0" * 43)
                with self.assertRaises(ssl.SSLCertVerificationError):
                    wrong_pin_client.request_json("GET", "/api/v1/ping", signed=False)

                client = _PinnedMobileClient(state.port, state.tls_identity.spki_sha256_b64url)

                # Ping works unauthenticated; overview requires Ed25519 signature
                st_ping, ping = client.request_json("GET", "/api/v1/ping", signed=False)
                self.assertEqual(st_ping, 200)
                self.assertEqual(ping["protocol_version"], 1)
                self.assertTrue(ping["pair_active"])

                st_unauth, unauth = client.request_json("GET", "/api/v1/overview", signed=False)
                self.assertEqual(st_unauth, 401)
                self.assertEqual(unauth["error"]["code"], "AUTH_MISSING")

                # Pair phone
                paired = client.pair(sess.pairing_token)
                self.assertEqual(paired["role"], "handheld")

                # Zero /exec endpoints allowed
                for forbidden_ep in ("/exec", "/api/v1/exec", "/api/v1/powershell"):
                    st_exec, _ = client.request_json("POST", forbidden_ep, {"cmd": "whoami"})
                    self.assertEqual(st_exec, 404)

                # Overview, Doctor, Storage Games
                st_ov, ov = client.request_json("GET", "/api/v1/overview")
                self.assertEqual(st_ov, 200)
                self.assertEqual(ov["api_version"], 1)
                self.assertEqual(ov["paired_devices_count"], 1)

                st_doc, doc = client.request_json("GET", "/api/v1/health/doctor")
                self.assertEqual(st_doc, 200)
                self.assertTrue(doc["ok"])
                self.assertGreaterEqual(len(doc["audit_log"]), 1)

                st_games, games_res = client.request_json("GET", "/api/v1/storage/games")
                self.assertEqual(st_games, 200)
                game_ids = {g["id"] for g in games_res["games"]}
                self.assertIn("413150", game_ids)
                self.assertIn("Halo Infinite", game_ids)

                # Storage move: Xbox -> exFAT blocked (400 EXFAT_UNSUPPORTED)
                st_xb, xb_err = client.request_json(
                    "POST",
                    "/api/v1/storage/move",
                    {"appid": "Halo Infinite", "dest_drive": "D", "dry_run": True},
                )
                self.assertEqual(st_xb, 400)
                self.assertEqual(xb_err["error"]["code"], "EXFAT_UNSUPPORTED")

                # Storage move: Steam running blocked (409 STEAM_RUNNING)
                tx.steam_running = True
                st_sr, sr_err = client.request_json(
                    "POST",
                    "/api/v1/storage/move",
                    {"appid": "413150", "dest_drive": "D", "dry_run": True},
                )
                self.assertEqual(st_sr, 409)
                self.assertEqual(sr_err["error"]["code"], "STEAM_RUNNING")
                tx.steam_running = False

                # Storage move: dry_run=False without biometric header -> 403 CONFIRMATION_REQUIRED
                st_nb, nb_err = client.request_json(
                    "POST",
                    "/api/v1/storage/move",
                    {"appid": "413150", "dest_drive": "D", "dry_run": False},
                    confirmed=False,
                )
                self.assertEqual(st_nb, 403)
                self.assertEqual(nb_err["error"]["code"], "CONFIRMATION_REQUIRED")

                # Shared OperationLockManager: desktop web lock causes 409 CONFLICT_LOCKED
                with shared_lock.acquire("storage.move", holder="desktop_web", job_id="desk123"):
                    st_lk, lk_err = client.request_json(
                        "POST",
                        "/api/v1/saves/backup",
                        {"dry_run": False},
                    )
                    self.assertEqual(st_lk, 409)
                    self.assertEqual(lk_err["error"]["code"], "CONFLICT_LOCKED")
                    self.assertEqual(lk_err["error"]["details"]["holder"], "desktop_web")

                # SD-to-NTFS migration hook: C: blocked (400), omitted confirm_token blocked (400),
                # preflight failure fails closed with 0 Format-Volume calls, and valid confirm_token succeeds
                st_c_ntfs, c_err = client.request_json(
                    "POST",
                    "/api/v1/storage/migrate-sd-ntfs",
                    {"drive": "C", "staging_drive": "D", "dry_run": True},
                )
                self.assertEqual(st_c_ntfs, 400)
                self.assertEqual(c_err["error"]["code"], "SAFETY_VIOLATION")

                # staging_target="external_drive" without an explicit external staging_drive (or with C:) is blocked
                st_ext_missing, ext_missing_err = client.request_json(
                    "POST",
                    "/api/v1/storage/migrate-sd-ntfs",
                    {"drive": "D", "staging_target": "external_drive", "dry_run": True},
                )
                self.assertEqual(st_ext_missing, 400)
                self.assertEqual(ext_missing_err["error"]["code"], "SAFETY_VIOLATION")

                st_ext_c, ext_c_err = client.request_json(
                    "POST",
                    "/api/v1/storage/migrate-sd-ntfs",
                    {"drive": "D", "staging_target": "external_drive", "staging_drive": "C", "dry_run": True},
                )
                self.assertEqual(st_ext_c, 400)
                self.assertEqual(ext_c_err["error"]["code"], "SAFETY_VIOLATION")

                st_no_tok, no_tok_err = client.request_json(
                    "POST",
                    "/api/v1/storage/migrate-sd-ntfs",
                    {"drive": "D", "staging_drive": "C", "dry_run": False},
                    confirmed=True,
                )
                self.assertEqual(st_no_tok, 400)
                self.assertEqual(no_tok_err["error"]["code"], "SAFETY_VIOLATION")
                self.assertEqual(tx.format_volume_calls, 0)

                tx.fail_sd_preflight = True
                st_pf_fail, pf_err = client.request_json(
                    "POST",
                    "/api/v1/storage/migrate-sd-ntfs",
                    {
                        "drive": "D",
                        "staging_drive": "C",
                        "confirm_token": "FORMAT-D-TO-NTFS",
                        "dry_run": False,
                    },
                    confirmed=True,
                )
                self.assertEqual(st_pf_fail, 400)
                self.assertEqual(pf_err["error"]["code"], "SAFETY_VIOLATION")
                self.assertEqual(tx.format_volume_calls, 0)
                tx.fail_sd_preflight = False

                # Mock drive_root_overrides for POSIX sandbox D: migration + test Format-Volume ok: False -> failed job
                from ally_companion.features import sd_formatter as _sdf_mod

                orig_sdf = _sdf_mod.preview_or_migrate_sd_to_ntfs

                c_staging_vol = tx.root / "C_StagingVolume"
                c_staging_vol.mkdir(parents=True, exist_ok=True)

                def _sandboxed_sdf(*s_args: object, **s_kwargs: object) -> dict:
                    s_kwargs.setdefault(
                        "drive_root_overrides",
                        {"C": str(c_staging_vol), "D": str(tx.sd_steam_root)},
                    )
                    return orig_sdf(*s_args, **s_kwargs)

                with unittest.mock.patch.object(_sdf_mod, "preview_or_migrate_sd_to_ntfs", side_effect=_sandboxed_sdf):
                    st_d_prev, d_prev = client.request_json(
                        "POST",
                        "/api/v1/storage/migrate-sd-ntfs",
                        {"drive": "D", "staging_drive": "C", "dry_run": True},
                    )
                    self.assertEqual(st_d_prev, 200)
                    self.assertEqual(d_prev["target_fs"], "NTFS")

                    tx.fail_format_volume = True
                    st_fmt_fail, fmt_fail_job = client.request_json(
                        "POST",
                        "/api/v1/storage/migrate-sd-ntfs",
                        {
                            "drive": "D",
                            "staging_drive": "C",
                            "confirm_token": "FORMAT-D-TO-NTFS",
                            "dry_run": False,
                            "idempotency_key": "sd-fmt-fail-1",
                        },
                        confirmed=True,
                    )
                    self.assertEqual(st_fmt_fail, 202)
                    failed_ntfs = self._wait_for_job(client, fmt_fail_job["job_id"])
                    self.assertEqual(failed_ntfs["status"], "failed")
                    self.assertTrue(failed_ntfs.get("error"))
                    tx.fail_format_volume = False

                    st_d_run, d_run = client.request_json(
                        "POST",
                        "/api/v1/storage/migrate-sd-ntfs",
                        {
                            "drive": "D",
                            "staging_drive": "C",
                            "confirm_token": "FORMAT-D-TO-NTFS",
                            "dry_run": False,
                            "idempotency_key": "sd-fmt-ok-1",
                        },
                        confirmed=True,
                    )
                    self.assertEqual(st_d_run, 202)
                    done_ntfs = self._wait_for_job(client, d_run["job_id"])
                    self.assertEqual(done_ntfs["status"], "completed")

                # Orphaned shader cache cleaner endpoint (POST /api/v1/storage/clean-shader-cache)
                orphan_sc = tx.steam_root / "steamapps" / "shadercache" / "765432"
                orphan_sc.mkdir(parents=True, exist_ok=True)
                (orphan_sc / "foz.bin").write_bytes(b"ORPHAN_SHADER" * 20)
                st_sc_prev, sc_prev = client.request_json(
                    "POST",
                    "/api/v1/storage/clean-shader-cache",
                    {"dry_run": True},
                )
                self.assertEqual(st_sc_prev, 200)
                self.assertEqual(sc_prev["items"][0]["kind"], "steam_shadercache")
                st_sc_run, sc_run = client.request_json(
                    "POST",
                    "/api/v1/storage/clean-shader-cache",
                    {"dry_run": False},
                    confirmed=True,
                )
                self.assertEqual(st_sc_run, 200)
                self.assertGreaterEqual(sc_run["cleaned_count"], 1)
                self.assertFalse(orphan_sc.exists())

                # Saves backup & restore + SSE event stream check
                st_sb, sb_job = client.request_json(
                    "POST",
                    "/api/v1/saves/backup",
                    {"dry_run": False, "idempotency_key": "save-bak-1"},
                )
                self.assertEqual(st_sb, 202)
                # Idempotent retry returns identical job_id
                st_sb2, sb_job2 = client.request_json(
                    "POST",
                    "/api/v1/saves/backup",
                    {"dry_run": False, "idempotency_key": "save-bak-1"},
                )
                self.assertEqual(st_sb2, 202)
                self.assertEqual(sb_job2["job_id"], sb_job["job_id"])
                done_sb = self._wait_for_job(client, sb_job["job_id"])
                self.assertEqual(done_sb["status"], "completed")

                st_snaps, snaps = client.request_json("GET", "/api/v1/saves/snapshots")
                self.assertEqual(st_snaps, 200)
                self.assertGreaterEqual(len(snaps["snapshots"]), 1)
                snap_id = snaps["snapshots"][0]["snapshot_id"]

                st_sr_run, sr_job = client.request_json(
                    "POST",
                    "/api/v1/saves/restore",
                    {"snapshot_id": snap_id, "dry_run": False},
                    confirmed=True,
                )
                self.assertEqual(st_sr_run, 202)
                self.assertEqual(self._wait_for_job(client, sr_job["job_id"])["status"], "completed")
            finally:
                server.shutdown()
                server.server_close()

    def test_mode_a_handheld_fomod_mods_power_sse_tls_rotate_and_revocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tx = _PosixHandheldTransport(root / "handheld")
            power_fired: list[tuple[str, float]] = []
            cfg = CompanionConfig(mode="local_handheld", data_root=str(tx.backup_root))
            server, state = create_mobile_server(
                role="handheld",
                bind_host="127.0.0.1",
                port=0,
                cfg=cfg,
                device_name="ROG Ally X",
                tls_dir=root / "tls",
                devices_path=root / "paired_devices.json",
                transport_override=tx,
                power_delay_seconds=0.25,
                heartbeat_interval_seconds=0.3,
                power_action_hook=lambda act, _tx: power_fired.append((act, time.monotonic())),
            )
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()

            try:
                sess = state.pairing_manager.start_pairing(
                    spki_sha256_b64url=state.tls_identity.spki_sha256_b64url,
                    endpoints=[f"https://127.0.0.1:{state.port}"],
                )
                client = _PinnedMobileClient(state.port, state.tls_identity.spki_sha256_b64url)
                client.pair(sess.pairing_token)

                # Upload FOMOD mod archive via chunked upload -> preview FOMOD -> install Ultra -> toggle -> remove -> rollback
                fomod_bytes = _build_fomod_zip_bytes()
                fomod_sha = hashlib.sha256(fomod_bytes).hexdigest()
                st_up, up_init = client.request_json(
                    "POST",
                    "/api/v1/transfers/uploads",
                    {
                        "root": "inbox",
                        "rel_path": "SampleMod.zip",
                        "total_bytes": len(fomod_bytes),
                        "sha256": fomod_sha,
                    },
                    confirmed=True,
                )
                self.assertEqual(st_up, 200)
                st_chk, _ = client.put_chunk(up_init["upload_id"], 0, fomod_bytes)
                self.assertEqual(st_chk, 200)
                st_cmp, _ = client.request_json(
                    "POST",
                    f"/api/v1/transfers/uploads/{up_init['upload_id']}/complete",
                    {},
                )
                self.assertEqual(st_cmp, 200)

                # Anti-cheat game locked (403 ANTI_CHEAT_LOCKED)
                st_ac, ac_err = client.request_json("GET", "/api/v1/mods/games/999999")
                self.assertEqual(st_ac, 403)
                self.assertEqual(ac_err["error"]["code"], "ANTI_CHEAT_LOCKED")

                # Zip-Slip mod archive rejected before extraction (400 SAFETY_VIOLATION)
                slip_buf = io.BytesIO()
                with zipfile.ZipFile(slip_buf, "w") as szf:
                    szf.writestr("../../evil.dll", b"bad")
                slip_bytes = slip_buf.getvalue()
                st_sup, sup_init = client.request_json(
                    "POST",
                    "/api/v1/transfers/uploads",
                    {
                        "root": "inbox",
                        "rel_path": "ZipSlip.zip",
                        "total_bytes": len(slip_bytes),
                        "sha256": hashlib.sha256(slip_bytes).hexdigest(),
                    },
                    confirmed=True,
                )
                self.assertEqual(st_sup, 200)
                client.put_chunk(sup_init["upload_id"], 0, slip_bytes)
                client.request_json(
                    "POST",
                    f"/api/v1/transfers/uploads/{sup_init['upload_id']}/complete",
                    {},
                )
                st_slip, slip_err = client.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/install",
                    {"source": {"type": "upload", "upload_id": sup_init["upload_id"]}, "dry_run": True},
                )
                self.assertEqual(st_slip, 400)
                self.assertEqual(slip_err["error"]["code"], "SAFETY_VIOLATION")

                # Mod catalog + exclude/unexclude round-trip
                st_cat, cat_out = client.request_json("GET", "/api/v1/mods/catalog?game_id=413150")
                self.assertEqual(st_cat, 200)
                self.assertGreaterEqual(len(cat_out["results"]), 1)

                st_ex, ex_out = client.request_json("POST", "/api/v1/mods/exclude", {"name": "CustomTitle"})
                self.assertEqual(st_ex, 200)
                self.assertIn("CustomTitle", ex_out["excluded_games"])
                st_unex, unex_out = client.request_json("POST", "/api/v1/mods/unexclude", {"name": "CustomTitle"})
                self.assertEqual(st_unex, 200)
                self.assertNotIn("CustomTitle", unex_out["excluded_games"])

                # FOMOD dry-run preview + install selecting non-default "Ultra" via mobile synthetic group_0_0_* ID!
                st_mp, mod_prev = client.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/install",
                    {"source": {"type": "upload", "upload_id": up_init["upload_id"]}, "dry_run": True},
                )
                self.assertEqual(st_mp, 200)
                self.assertTrue(mod_prev["has_fomod"])
                self.assertEqual(mod_prev["fomod_steps"][0]["name"], "Edition")
                mobile_group_id = mod_prev["fomod_steps"][0]["groups"][0]["id"]
                self.assertTrue(mobile_group_id.startswith("group_0_0_"))

                # FOMOD install selecting non-default "Ultra" using the exact FomodWizardModal key shape!
                st_mi, mod_job = client.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/install",
                    {
                        "source": {"type": "upload", "upload_id": up_init["upload_id"]},
                        "fomod_choices": {mobile_group_id: ["Ultra"]},
                        "dry_run": False,
                    },
                    confirmed=True,
                )
                self.assertEqual(st_mi, 202)
                self.assertEqual(self._wait_for_job(client, mod_job["job_id"])["status"], "completed")

                manifest_file = (
                    tx.steam_root
                    / "steamapps"
                    / "common"
                    / "Stardew Valley"
                    / "Mods"
                    / "SampleMod"
                    / "manifest.json"
                )
                self.assertTrue(manifest_file.is_file())
                self.assertIn("Ultra", manifest_file.read_text(encoding="utf-8"))

                # Toggle disable -> enable -> remove (records backup) -> rollback
                st_dis, _ = client.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/toggle",
                    {"mod_name": "SampleMod", "action": "disable"},
                    confirmed=True,
                )
                self.assertEqual(st_dis, 200)
                self.assertFalse(manifest_file.exists())

                st_en, _ = client.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/toggle",
                    {"mod_name": "SampleMod", "action": "enable"},
                    confirmed=True,
                )
                self.assertEqual(st_en, 200)
                self.assertTrue(manifest_file.is_file())

                st_rem, rem_out = client.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/remove",
                    {"mod_name": "SampleMod", "dry_run": False},
                    confirmed=True,
                )
                self.assertEqual(st_rem, 200)
                self.assertFalse(manifest_file.exists())
                backup_id = rem_out["backup_id"]
                self.assertTrue(backup_id)

                st_rb, rb_out = client.request_json(
                    "POST",
                    f"/api/v1/mods/backups/{backup_id}/rollback",
                    {"dry_run": False},
                    confirmed=True,
                )
                self.assertEqual(st_rb, 200)
                self.assertEqual(rb_out["restored_count"], 1)
                self.assertTrue(manifest_file.is_file())

                # Presets, Streaming, and Delayed Power Action (+0.25s test delay)
                st_pr, _ = client.request_json("GET", "/api/v1/presets")
                self.assertEqual(st_pr, 200)

                st_st, _ = client.request_json("GET", "/api/v1/streaming")
                self.assertEqual(st_st, 200)
                st_bad_app, _ = client.request_json(
                    "POST",
                    "/api/v1/streaming/launch",
                    {"app_id": "cmd.exe"},
                )
                self.assertEqual(st_bad_app, 400)
                st_ok_app, _ = client.request_json(
                    "POST",
                    "/api/v1/streaming/launch",
                    {"app_id": "moonlight"},
                )
                self.assertEqual(st_ok_app, 200)

                hib_patch = unittest.mock.patch(
                    "ally_companion.features.battery.query_hibernate_available", return_value=True
                )
                hib_patch.start()
                self.addCleanup(hib_patch.stop)
                t_before_power = time.monotonic()
                st_pwr, pwr_out = client.request_json(
                    "POST",
                    "/api/v1/power/action",
                    {"action": "hibernate", "dry_run": False, "confirm_disconnect": True},
                    confirmed=True,
                )
                t_resp_received = time.monotonic()
                self.assertEqual(st_pwr, 200)
                self.assertTrue(pwr_out["will_disconnect"])
                # Verify HTTP 200 returned BEFORE the delayed timer executed!
                self.assertEqual(power_fired, [])
                deadline = time.monotonic() + 20  # a busy computer runs the timer late
                while not power_fired and time.monotonic() < deadline:
                    time.sleep(0.05)
                time.sleep(0.2)
                self.assertEqual(len(power_fired), 1)
                self.assertEqual(power_fired[0][0], "hibernate")
                self.assertGreater(power_fired[0][1], t_resp_received)
                self.assertGreaterEqual(power_fired[0][1] - t_before_power, 0.2)

                # SSE GET /api/v1/events heartbeat stream
                sse_path = "/api/v1/events?max_events=1"
                ts_ms = int(time.time() * 1000)
                nonce = secrets.token_hex(16)
                sig = sign_canonical_ed25519(
                    client.sk,
                    method="GET",
                    raw_path_and_query=sse_path,
                    timestamp_ms=ts_ms,
                    nonce=nonce,
                )
                conn = client._connect_verified()
                try:
                    conn.request(
                        "GET",
                        sse_path,
                        headers={
                            "X-Ally-Client-Id": client.client_id,
                            "X-Ally-Timestamp": str(ts_ms),
                            "X-Ally-Nonce": nonce,
                            "X-Ally-Signature": sig,
                        },
                    )
                    sse_resp = conn.getresponse()
                    self.assertEqual(sse_resp.status, 200)
                    sse_text = sse_resp.read().decode("utf-8")
                    self.assertIn("event: system.heartbeat", sse_text)
                finally:
                    conn.close()

                # Only the host can rotate the certificate: even an approved request from a phone changes nothing
                st_rot, _ = client.request_json(
                    "POST",
                    "/api/v1/tls/rotate",
                    {},
                    confirmed=True,
                )
                self.assertEqual(st_rot, 403)

                # Self-unpair revokes access immediately
                st_del, _ = client.request_json(
                    "DELETE",
                    "/api/v1/devices/self",
                    confirmed=True,
                )
                self.assertEqual(st_del, 200)
                st_after, after_err = client.request_json("GET", "/api/v1/devices")
                self.assertEqual(st_after, 401)
                self.assertEqual(after_err["error"]["code"], "AUTH_REVOKED")
            finally:
                server.shutdown()
                server.server_close()

    def test_mode_b_bridge_multi_handheld_routing_sleep_503_and_stage_push(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ally1_tx = _PosixHandheldTransport(root / "ally1", online=True)
            ally2_tx = _PosixHandheldTransport(root / "ally2", online=False)
            bridge_stage = root / "bridge_staging"
            bridge_stage.mkdir(parents=True, exist_ok=True)
            staged_rom = bridge_stage / "homebrew.gba"
            staged_rom.write_bytes(b"GBA-HOMEBREW-ROM-DATA" * 100)

            ally1_vault = root / "ally1_vault_empty"
            ally2_vault = root / "ally2_custom_vault"
            (ally1_vault / "Saves").mkdir(parents=True, exist_ok=True)
            (ally2_vault / "Saves").mkdir(parents=True, exist_ok=True)
            (ally2_vault / "Saves" / "EmuDeckSaves_20261222_100000.zip").write_bytes(b"PK_FRESH_ALLY2_BACKUP")
            custom_emu_bridge = root / "custom_bridge_emu"
            (custom_emu_bridge / "roms" / "snes").mkdir(parents=True, exist_ok=True)

            cfg = CompanionConfig(mode="remote_ssh", custom_emulation_root=str(custom_emu_bridge))
            cfg.upsert_device(
                device_id="ally-one",
                name="Ally One",
                host="192.168.1.20",
                data_root=str(ally1_vault),
            )
            cfg.upsert_device(
                device_id="ally-two",
                name="Ally Two",
                host="192.168.1.21",
                data_root=str(ally2_vault),
                activate=False,
            )

            server, state = create_mobile_server(
                role="bridge",
                bind_host="127.0.0.1",
                port=0,
                cfg=cfg,
                device_name="Home PC Bridge",
                tls_dir=root / "tls",
                devices_path=root / "paired_devices.json",
                handheld_transports={"ally-one": ally1_tx, "ally-two": ally2_tx},
                bridge_staging_dir=bridge_stage,
            )
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()

            try:
                sess = state.pairing_manager.start_pairing(
                    spki_sha256_b64url=state.tls_identity.spki_sha256_b64url,
                    endpoints=[f"https://127.0.0.1:{state.port}"],
                )
                client = _PinnedMobileClient(state.port, state.tls_identity.spki_sha256_b64url)
                client.pair(sess.pairing_token)

                # Online handheld 1 succeeds via /api/v1/h/ally-one/overview
                st_h1, h1_ov = client.request_json("GET", "/api/v1/h/ally-one/overview")
                self.assertEqual(st_h1, 200)
                self.assertEqual(h1_ov["role"], "bridge")

                # Sleeping handheld 2 returns 503 HANDHELD_UNREACHABLE
                st_h2, h2_err = client.request_json("GET", "/api/v1/h/ally-two/overview")
                self.assertEqual(st_h2, 503)
                self.assertEqual(h2_err["error"]["code"], "HANDHELD_UNREACHABLE")

                # Path traversal in bridge/stage-push is blocked
                st_trav, _ = client.request_json(
                    "POST",
                    "/api/v1/h/ally-one/bridge/stage-push",
                    {"staged_name": "../outside.bin", "dest_root": "emulation_roms"},
                    confirmed=True,
                )
                self.assertEqual(st_trav, 400)

                # Valid PC Bridge stage-push transfers file directly to handheld 1 emulation_roms
                st_push, push_job = client.request_json(
                    "POST",
                    "/api/v1/h/ally-one/bridge/stage-push",
                    {
                        "staged_name": "homebrew.gba",
                        "dest_root": "emulation_roms",
                        "dest_rel_dir": "gba",
                        "dry_run": False,
                    },
                    confirmed=True,
                )
                self.assertEqual(st_push, 202)
                done_push = self._wait_for_job(client, push_job["job_id"])
                self.assertEqual(done_push["status"], "completed")
                landed = custom_emu_bridge / "roms" / "gba" / "homebrew.gba"
                self.assertTrue(landed.is_file())
                self.assertEqual(sha256_file(landed), sha256_file(staged_rom))
                self.assertEqual(getattr(ally1_tx, "_ally_custom_emulation_root", ""), str(custom_emu_bridge))

                # Wake secondary handheld ally-two (non-active profile) and verify per-device custom data_root on /travel
                ally2_tx.online = True
                st_tr1, tr1_out = client.request_json("GET", "/api/v1/h/ally-one/travel")
                self.assertEqual(st_tr1, 200)
                tr1_saves = next(c for c in tr1_out["checks"] if c["id"] == "save_backup_freshness")
                self.assertNotEqual(tr1_saves["status"], "ready")

                st_tr2, tr2_out = client.request_json("GET", "/api/v1/h/ally-two/travel")
                self.assertEqual(st_tr2, 200)
                tr2_saves = next(c for c in tr2_out["checks"] if c["id"] == "save_backup_freshness")
                self.assertEqual(tr2_saves["status"], "ready")
                self.assertEqual(getattr(ally2_tx, "_ally_custom_emulation_root", ""), str(custom_emu_bridge))

                # Verify custom tls_dir and devices_path outside ALLY_COMPANION_CONFIG_DIR report ready phone_companion
                empty_cfg_dir = root / "isolated_empty_cfg_dir"
                empty_cfg_dir.mkdir(parents=True, exist_ok=True)
                with unittest.mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(empty_cfg_dir)}):
                    st_caps, caps_out = client.request_json("GET", "/api/v1/h/ally-one/capabilities")
                    self.assertEqual(st_caps, 200)
                    phone_cap_get = caps_out["capabilities"]["phone_companion"]
                    self.assertTrue(phone_cap_get["details"]["tls_cert_ready"])
                    self.assertEqual(phone_cap_get["details"]["paired_devices_count"], 1)
                    self.assertEqual(phone_cap_get["state"], "ready")

                    st_en_ph, en_ph_out = client.request_json(
                        "POST",
                        "/api/v1/h/ally-one/capabilities/setup",
                        {"capability_id": "phone_companion", "action_id": "enable_phone_companion"},
                        confirmed=True,
                    )
                    self.assertEqual(st_en_ph, 200)
                    upd_phone = en_ph_out["updated_capability"]
                    self.assertTrue(upd_phone["details"]["tls_cert_ready"])
                    self.assertEqual(upd_phone["details"]["paired_devices_count"], 1)
                    self.assertEqual(upd_phone["state"], "ready")
            finally:
                server.shutdown()
                server.server_close()

    def test_cli_helpers_and_powershell_mobile_firewall_scripts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tls_dir = root / "tls"
            dev_path = root / "paired_devices.json"

            # 1. run_pair_mobile_cli generates QR SVG + JSON session
            svg_file = root / "pair_card.svg"
            out_pair = io.StringIO()
            rc_pair = run_pair_mobile_cli(
                ["--role", "handheld", "--port", "8766", "--json", "--svg-out", str(svg_file)],
                tls_dir=tls_dir,
                devices_path=dev_path,
                out=out_pair,
            )
            self.assertEqual(rc_pair, 0)
            pair_json = json.loads(out_pair.getvalue())
            self.assertTrue(pair_json["uri"].startswith("allypair://v1?"))
            self.assertTrue(svg_file.is_file())

            # 2. run_devices_cli list & revoke-all
            out_dev = io.StringIO()
            self.assertEqual(run_devices_cli(["list", "--json"], devices_path=dev_path, out=out_dev), 0)
            self.assertEqual(json.loads(out_dev.getvalue())["devices"], [])

            out_rev = io.StringIO()
            self.assertEqual(
                run_devices_cli(["revoke-all", "--json"], devices_path=dev_path, out=out_rev),
                0,
            )
            self.assertEqual(json.loads(out_rev.getvalue())["revoked_count"], 0)

            # 3. run_agent_cli & run_bridge_cli clean start/stop in demo mode
            stop_a = threading.Event()
            out_a = io.StringIO()
            t_a = threading.Thread(
                target=lambda: run_agent_cli(
                    bind="127.0.0.1",
                    port=0,
                    demo=True,
                    tls_dir=tls_dir,
                    devices_path=dev_path,
                    stop_event=stop_a,
                    out=out_a,
                ),
                daemon=True,
            )
            t_a.start()
            deadline = time.monotonic() + 5.0
            while "allypair://v1?" not in out_a.getvalue() and time.monotonic() < deadline:
                time.sleep(0.05)
            stop_a.set()
            t_a.join(timeout=5.0)
            self.assertIn("allypair://v1?", out_a.getvalue())

            stop_b = threading.Event()
            out_b = io.StringIO()
            t_b = threading.Thread(
                target=lambda: run_bridge_cli(
                    bind="127.0.0.1",
                    port=0,
                    demo=True,
                    tls_dir=tls_dir,
                    devices_path=dev_path,
                    stop_event=stop_b,
                    out=out_b,
                ),
                daemon=True,
            )
            t_b.start()
            deadline = time.monotonic() + 5.0
            while "allypair://v1?" not in out_b.getvalue() and time.monotonic() < deadline:
                time.sleep(0.05)
            stop_b.set()
            t_b.join(timeout=5.0)
            self.assertIn("BRIDGE", out_b.getvalue())

            # 4. Inspect Setup-Handheld-Mobile.ps1 & Undo-Handheld-Mobile.ps1 security invariants
            setup_ps1 = (STAGED_ROOT / "setup" / "Setup-Handheld-Mobile.ps1").read_text(encoding="utf-8")
            undo_ps1 = (STAGED_ROOT / "setup" / "Undo-Handheld-Mobile.ps1").read_text(encoding="utf-8")

            self.assertIn("AllyCompanion-Mobile-In-TCP", setup_ps1)
            self.assertIn("-Profile Private", setup_ps1)
            self.assertIn("100.64.0.0/10", setup_ps1)
            self.assertIn("fd7a:115c:a1e0::/48", setup_ps1)
            self.assertIn("$SandboxRoot", setup_ps1)
            self.assertIn("$DryRun", setup_ps1)
            self.assertNotIn("-Profile Any", setup_ps1)
            self.assertNotIn("-Profile Public", setup_ps1)
            self.assertNotIn("-RemoteAddress Any", setup_ps1)

            self.assertIn("AllyCompanion-Mobile-In-TCP", undo_ps1)
            self.assertIn("Remove-NetFirewallRule", undo_ps1)
            self.assertIn("paired_devices.json", undo_ps1)
            self.assertIn("$SandboxRoot", undo_ps1)
            self.assertIn("$DryRun", undo_ps1)

            # If pwsh is installed on this host, execute both scripts in -DryRun and -SandboxRoot
            pwsh = shutil.which("pwsh")
            if pwsh:
                sb = root / "ps_sandbox"
                dry_proc = subprocess.run(
                    [
                        pwsh,
                        "-NoProfile",
                        "-File",
                        str(STAGED_ROOT / "setup" / "Setup-Handheld-Mobile.ps1"),
                        "-DryRun",
                        "-AllowedSubnet",
                        "192.168.50.0/24",
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=True,
                )
                dry_obj = json.loads(dry_proc.stdout)
                self.assertEqual(dry_obj["firewall_rule"]["profile"], "Private")
                self.assertIn("192.168.50.0/24", dry_obj["firewall_rule"]["remote_address"])
                self.assertIn("100.64.0.0/10", dry_obj["firewall_rule"]["remote_address"])

                subprocess.run(
                    [
                        pwsh,
                        "-NoProfile",
                        "-File",
                        str(STAGED_ROOT / "setup" / "Setup-Handheld-Mobile.ps1"),
                        "-SandboxRoot",
                        str(sb),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=True,
                )
                self.assertTrue((sb / ".ally-companion" / "mobile_setup_state.json").is_file())

                subprocess.run(
                    [
                        pwsh,
                        "-NoProfile",
                        "-File",
                        str(STAGED_ROOT / "setup" / "Undo-Handheld-Mobile.ps1"),
                        "-SandboxRoot",
                        str(sb),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=True,
                )
                self.assertFalse((sb / ".ally-companion" / "mobile_setup_state.json").exists())
                self.assertFalse((sb / ".ally-companion" / "tls").exists())

    def test_round2_hibernate_false_propagation_mode_b_remote_ssh_mods_smapi_updates_tls_rotate_and_sse_cleanup(
        self,
    ) -> None:
        from ally_companion.features.health import run_health_audit
        from ally_companion.features.snapshot import collect_overview_snapshot

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. End-to-end all_schemes_hibernate == False propagation across collect_overview_snapshot -> run_health_audit & /api/v1/overview
            class _SleepPowerPlanTx(_PosixHandheldTransport):
                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    res = super().run_python(script, timeout=timeout)
                    if "probe_hardware_and_diagnostics" in script and res.ok:
                        obj = json.loads(res.stdout)
                        obj["presets_current"]["all_schemes_hibernate"] = False
                        obj["system"].pop("all_schemes_hibernate", None)
                        return CommandResult(0, json.dumps(obj), "")
                    return res

            sleep_tx = _SleepPowerPlanTx(root / "sleep_hh")
            raw_snap = collect_overview_snapshot(sleep_tx)
            self.assertFalse(raw_snap["presets_current"]["all_schemes_hibernate"])
            self.assertFalse(raw_snap["system"]["all_schemes_hibernate"])

            health_out = run_health_audit(sleep_tx)
            self.assertIn("all_schemes_hibernate", health_out["system"])
            self.assertFalse(health_out["system"]["all_schemes_hibernate"])

            srv_sleep, st_sleep = create_mobile_server(
                role="handheld",
                bind_host="127.0.0.1",
                port=0,
                cfg=CompanionConfig(mode="local_handheld", data_root=str(sleep_tx.backup_root)),
                tls_dir=root / "sleep_tls",
                devices_path=root / "sleep_devs.json",
                transport_override=sleep_tx,
                heartbeat_interval_seconds=0.2,
            )
            t_sleep = threading.Thread(target=srv_sleep.serve_forever, daemon=True)
            t_sleep.start()
            try:
                sess = st_sleep.pairing_manager.start_pairing(
                    spki_sha256_b64url=st_sleep.tls_identity.spki_sha256_b64url,
                    endpoints=[f"https://127.0.0.1:{srv_sleep.server_port}"],
                )
                c_sleep = _PinnedMobileClient(srv_sleep.server_port, st_sleep.tls_identity.spki_sha256_b64url)
                c_sleep.pair(sess.pairing_token)
                st_ov, ov_payload = c_sleep.request_json("GET", "/api/v1/overview?force=1")
                self.assertEqual(st_ov, 200)
                self.assertFalse(ov_payload["system"]["all_schemes_hibernate"])

                # 2. SSE /api/v1/events disconnect MUST unregister its revocation listener from PairingManager
                listeners_before = len(st_sleep.pairing_manager._revocation_callbacks)
                st_sse, sse_raw = c_sleep.request_raw("GET", "/api/v1/events?max_events=1")
                self.assertEqual(st_sse, 200)
                self.assertIn(b"system.heartbeat", sse_raw)
                deadline = time.monotonic() + 2.0
                while len(st_sleep.pairing_manager._revocation_callbacks) > listeners_before and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(len(st_sleep.pairing_manager._revocation_callbacks), listeners_before)

                # 3. A phone may not rotate TLS; rotation on the host keeps LAN and Tailscale IP SANs
                st_rot, _ = c_sleep.request_json("POST", "/api/v1/tls/rotate", {}, confirmed=True)
                self.assertEqual(st_rot, 403)
                rotate_tls_identity(
                    tls_dir=st_sleep.tls_identity.cert_path.parent,
                    extra_hosts=["127.0.0.1", "192.168.1.45", "100.64.0.42"],
                )
                rotated_cert = x509.load_pem_x509_certificate(st_sleep.tls_identity.cert_path.read_bytes())
                san_ext = rotated_cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
                san_ips = {str(ip) for ip in san_ext.value.get_values_for_type(x509.IPAddress)}
                self.assertIn("192.168.1.45", san_ips)
                self.assertIn("100.64.0.42", san_ips)
            finally:
                srv_sleep.shutdown()
                srv_sleep.server_close()

            # 4. Mode B (role="bridge", mode_name="remote_ssh", Windows handheld paths D:\AllyCompanion -> is_local=False)
            # chunked upload -> complete_upload -> mod install (source="upload" & source="inbox") + SMAPI live update check
            class _WindowsRemoteSshTransport:
                mode_name = "remote_ssh"
                target_label = "Player@192.168.1.55"

                def __init__(self, base: Path) -> None:
                    self.base = base
                    self.c_root = base / "remote_win_c"
                    self.d_root = base / "remote_win_d"
                    stardew_common = self.c_root / "Steam" / "steamapps" / "common" / "Stardew Valley"
                    for d in (
                        stardew_common,
                        self.c_root / "Users" / "Player" / "Downloads",
                        self.c_root / "Users" / "Player" / "Pictures" / "Screenshots",
                        self.d_root / "AllyCompanion" / "Inbox",
                        self.d_root / "AllyCompanion" / "Saves",
                        self.d_root / "Emulation" / "roms",
                    ):
                        d.mkdir(parents=True, exist_ok=True)
                    (stardew_common / "Stardew Valley.dll").write_bytes(b"SDV_DLL")
                    (self.c_root / "Steam" / "steamapps" / "appmanifest_413150.acf").write_text(
                        '"AppState"\n{\n\t"appid"\t\t"413150"\n\t"name"\t\t"Stardew Valley"\n'
                        '\t"installdir"\t\t"Stardew Valley"\n\t"SizeOnDisk"\t\t"512"\n}\n',
                        encoding="utf-8",
                    )

                def _win_to_posix(self, raw_p: str) -> Path:
                    norm = raw_p.replace("/", "\\")
                    if norm.upper().startswith("C:\\"):
                        rel = norm[3:].strip("\\")
                        return (self.c_root / Path(*rel.split("\\"))) if rel else self.c_root
                    if norm.upper().startswith("D:\\"):
                        rel = norm[3:].strip("\\")
                        return (self.d_root / Path(*rel.split("\\"))) if rel else self.d_root
                    return Path(raw_p)

                def probe(self) -> dict:
                    return {"ok": True, "mode": "remote_ssh", "target": self.target_label}

                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    return CommandResult(0, "explorer", "")

                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    if '"volumes": vols' in script and "probe_volumes_fallback" in script:
                        return CommandResult(
                            0,
                            json.dumps(
                                {
                                    "username": "Player",
                                    "user_profile": r"C:\Users\Player",
                                    "steam_path": r"C:\Steam",
                                    "steam_libraries": [r"C:\Steam"],
                                    "xbox_roots": [],
                                    "epic_roots": [],
                                    "gog_roots": [],
                                    "emulation_roots": [r"D:\Emulation"],
                                    "volumes": [
                                        {
                                            "letter": "C",
                                            "root": "C:\\",
                                            "fs": "NTFS",
                                            "label": "OS",
                                            "free_bytes": 80 * 1024**3,
                                            "total_bytes": 512 * 1024**3,
                                        },
                                        {
                                            "letter": "D",
                                            "root": "D:\\",
                                            "fs": "NTFS",
                                            "label": "AllySD",
                                            "free_bytes": 100 * 1024**3,
                                            "total_bytes": 256 * 1024**3,
                                        },
                                    ],
                                }
                            ),
                            "",
                        )

                    # Translate Windows C:\ and D:\ literals inside the remote Python script to the isolated remote_win_c/d sandbox
                    import re as _re

                    c_norm = os.path.normcase(os.path.abspath(str(self.c_root)))
                    d_norm = os.path.normcase(os.path.abspath(str(self.d_root)))

                    def _repl_json_win(m: _re.Match[str]) -> str:
                        try:
                            raw_unescaped = json.loads(m.group(0))
                            cand_norm = os.path.normcase(os.path.abspath(str(raw_unescaped)))
                            if cand_norm.startswith((c_norm, d_norm)):
                                return m.group(0)
                        except (ValueError, OSError):
                            pass
                        drive_let = m.group(1).upper()
                        rest = m.group(2).replace("\\\\", "/")
                        target_base = self.c_root if drive_let == "C" else self.d_root
                        mapped = str(target_base / rest.lstrip("/")) if rest.strip("/") else str(target_base)
                        return json.dumps(mapped)

                    translated = _re.sub(
                        r'"([CDcd]):\\\\([^"]*)"',
                        _repl_json_win,
                        script,
                    )
                    shim = (
                        "import ntpath as _nt, os as _os\n"
                        "def _norm_join(a, *p):\n"
                        "    parts = [s.replace('\\\\', '/') for s in (a, *p)]\n"
                        "    return _os.path.normpath('/'.join(x.strip('/') if i > 0 else x.rstrip('/') for i, x in enumerate(parts) if x))\n"
                    )
                    env = os.environ.copy()
                    env["PYTHONDONTWRITEBYTECODE"] = "1"
                    env["USERPROFILE"] = str(self.c_root / "Users" / "Player")
                    proc = subprocess.run(
                        [sys.executable, "-X", "utf8", "-u", "-"],
                        input=shim + translated,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        env=env,
                        timeout=timeout,
                        check=False,
                    )
                    return CommandResult(proc.returncode, proc.stdout, proc.stderr)

                def upload_file(self, local_path: str | Path, remote_win_path: str, **kwargs) -> dict:
                    src = Path(local_path)
                    dst = self._win_to_posix(remote_win_path)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}

                def download_file(self, remote_win_path: str, local_path: str | Path, **kwargs) -> dict:
                    src = self._win_to_posix(remote_win_path)
                    dst = Path(local_path)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}

            win_tx = _WindowsRemoteSshTransport(root / "mode_b_remote")
            bridge_cfg = CompanionConfig(
                mode="remote_ssh",
                host="192.168.1.55",
                ssh_user="Player",
                data_root=r"D:\AllyCompanion",
            )
            srv_b, st_b = create_mobile_server(
                role="bridge",
                bind_host="127.0.0.1",
                port=0,
                cfg=bridge_cfg,
                tls_dir=root / "bridge_r2_tls",
                devices_path=root / "bridge_r2_devs.json",
                transport_override=win_tx,
            )
            t_b = threading.Thread(target=srv_b.serve_forever, daemon=True)
            t_b.start()
            try:
                sess_b = st_b.pairing_manager.start_pairing(
                    spki_sha256_b64url=st_b.tls_identity.spki_sha256_b64url,
                    endpoints=[f"https://127.0.0.1:{srv_b.server_port}"],
                )
                c_b = _PinnedMobileClient(srv_b.server_port, st_b.tls_identity.spki_sha256_b64url)
                c_b.pair(sess_b.pairing_token)

                # Build SMAPI mod zip whose folder name differs from UniqueID and includes lenient JSON comments
                mod1_buf = io.BytesIO()
                with zipfile.ZipFile(mod1_buf, "w") as zf:
                    zf.writestr(
                        "[CP] Lookup Folder/manifest.json",
                        '{\n  // Lenient SMAPI manifest comment\n  "Name": "Lookup Anything",\n  "UniqueID": "Pathoschild.LookupAnything",\n  "Version": "1.45.0",\n}\n',
                    )
                    zf.writestr("[CP] Lookup Folder/content.json", '{"Format":"2.0.0"}')
                mod1_bytes = mod1_buf.getvalue()
                mod1_sha = hashlib.sha256(mod1_bytes).hexdigest()

                st_init, init_out = c_b.request_json(
                    "POST",
                    "/api/v1/transfers/uploads",
                    {
                        "root": "inbox",
                        "rel_path": "LookupBridgeUpload.zip",
                        "total_bytes": len(mod1_bytes),
                        "sha256": mod1_sha,
                        "chunk_size": 65536,
                        "overwrite": False,
                        "idempotency_key": "bridge_up_idem_0001",
                    },
                    confirmed=True,
                )
                self.assertIn(st_init, (200, 201), init_out)
                up_id = init_out["upload_id"]

                st_put, _ = c_b.put_chunk(up_id, 0, mod1_bytes)
                self.assertEqual(st_put, 200)

                st_comp, comp_out = c_b.request_json(
                    "POST",
                    f"/api/v1/transfers/uploads/{up_id}/complete",
                    {"sha256": mod1_sha},
                )
                self.assertEqual(st_comp, 200, comp_out)
                self.assertEqual(comp_out["path"], r"D:\AllyCompanion\Inbox\LookupBridgeUpload.zip")
                self.assertFalse(Path(comp_out["path"]).exists())
                self.assertFalse(st_b.transfer_manager._completed_uploads[up_id]["is_local"])

                # Preview & execute install from source={"type": "upload", "upload_id": up_id}
                st_prev1, prev1 = c_b.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/install",
                    {
                        "dry_run": True,
                        "source": {"type": "upload", "upload_id": up_id},
                        "idempotency_key": "bridge_mod_prev_1",
                    },
                )
                self.assertEqual(st_prev1, 200, prev1)
                self.assertTrue(prev1["dry_run"])

                st_inst1, inst1_job = c_b.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/install",
                    {
                        "dry_run": False,
                        "source": {"type": "upload", "upload_id": up_id},
                        "idempotency_key": "bridge_mod_exec_1",
                    },
                    confirmed=True,
                )
                self.assertEqual(st_inst1, 202, inst1_job)
                done1 = self._wait_for_job(c_b, inst1_job["job_id"])
                self.assertEqual(done1["status"], "completed", done1)
                remote_mods_dir = win_tx.c_root / "Steam" / "steamapps" / "common" / "Stardew Valley" / "Mods"
                self.assertTrue((remote_mods_dir / "[CP] Lookup Folder" / "manifest.json").is_file())

                # Also test source={"type": "inbox", "rel_path": "DirectInboxMod.zip"} when is_local is False!
                mod2_path = win_tx.d_root / "AllyCompanion" / "Inbox" / "DirectInboxMod.zip"
                with zipfile.ZipFile(mod2_path, "w") as zf:
                    zf.writestr(
                        "DirectInboxMod/manifest.json",
                        '{"Name":"Direct Inbox","UniqueID":"Author.DirectInbox","Version":"2.1.0"}',
                    )

                st_prev2, prev2 = c_b.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/install",
                    {
                        "dry_run": True,
                        "source": {"type": "inbox", "rel_path": "DirectInboxMod.zip"},
                        "idempotency_key": "bridge_mod_prev_2",
                    },
                )
                self.assertEqual(st_prev2, 200, prev2)

                st_inst2, inst2_job = c_b.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/install",
                    {
                        "dry_run": False,
                        "source": {"type": "inbox", "rel_path": "DirectInboxMod.zip"},
                        "idempotency_key": "bridge_mod_exec_2",
                    },
                    confirmed=True,
                )
                self.assertEqual(st_inst2, 202, inst2_job)
                done2 = self._wait_for_job(c_b, inst2_job["job_id"])
                self.assertEqual(done2["status"], "completed", done2)
                self.assertTrue((remote_mods_dir / "DirectInboxMod" / "manifest.json").is_file())

                # 5. Live SMAPI update check passes manifest.json UniqueID & Version instead of folder name & "0.0.1"
                captured_smapi_queries: list[list[Any]] = []

                def _fake_smapi_search(mods_arg: list[Any], timeout: int = 10) -> list[dict[str, Any]]:
                    captured_smapi_queries.append(list(mods_arg))
                    return [
                        {
                            "id": "Pathoschild.LookupAnything",
                            "installed_version": "1.45.0",
                            "latest_version": "1.46.0",
                            "has_update": True,
                        },
                        {
                            "id": "Author.DirectInbox",
                            "installed_version": "2.1.0",
                            "latest_version": "2.1.0",
                            "has_update": False,
                        },
                    ]

                with unittest.mock.patch("ally_companion.api.handlers.search_smapi_mods", side_effect=_fake_smapi_search):
                    st_upd, upd_body = c_b.request_json(
                        "POST",
                        "/api/v1/mods/games/413150/updates",
                        {"live": True},
                    )
                self.assertEqual(st_upd, 200, upd_body)
                self.assertEqual(len(captured_smapi_queries), 1)
                by_uid = {item["id"]: item["installedVersion"] for item in captured_smapi_queries[0]}
                self.assertEqual(
                    by_uid,
                    {
                        "Pathoschild.LookupAnything": "1.45.0",
                        "Author.DirectInbox": "2.1.0",
                    },
                )

                # 6. Re-previewing an already-installed mod reports will_overwrite=True
                st_prev_ow, prev_ow = c_b.request_json(
                    "POST",
                    "/api/v1/mods/games/413150/install",
                    {
                        "dry_run": True,
                        "source": {"type": "inbox", "rel_path": "DirectInboxMod.zip"},
                        "idempotency_key": "bridge_mod_prev_ow",
                    },
                )
                self.assertEqual(st_prev_ow, 200, prev_ow)
                self.assertTrue(prev_ow["will_overwrite"])

                # 7. Lock-contention (409 CONFLICT_LOCKED) on POST /api/v1/power/action & POST /api/v1/agent/shutdown
                power_calls: list[str] = []
                st_b.power_action_hook = lambda act, _tx: power_calls.append(act)
                with st_b.lock_manager.acquire("storage.migrate_sd_ntfs", holder="desktop_web", job_id="job_sd_99"):
                    st_p_prev, p_prev_body = c_b.request_json(
                        "POST",
                        "/api/v1/power/action",
                        {"action": "hibernate", "dry_run": True},
                    )
                    self.assertEqual(st_p_prev, 200, p_prev_body)
                    self.assertFalse(p_prev_body["can_proceed"])
                    self.assertIsNotNone(p_prev_body["active_lock"])

                    for p_act in ("hibernate", "sleep", "restart"):
                        st_p_exec, p_exec_body = c_b.request_json(
                            "POST",
                            "/api/v1/power/action",
                            {"action": p_act, "dry_run": False, "confirm_disconnect": True},
                            confirmed=True,
                        )
                        self.assertEqual(st_p_exec, 409, p_exec_body)
                        self.assertEqual(p_exec_body["error"]["code"], "CONFLICT_LOCKED")

                    st_shut, shut_body = c_b.request_json(
                        "POST",
                        "/api/v1/agent/shutdown",
                        {},
                        confirmed=True,
                    )
                    self.assertEqual(st_shut, 409, shut_body)
                    self.assertEqual(shut_body["error"]["code"], "CONFLICT_LOCKED")
                    self.assertFalse(st_b.shutdown_event.is_set())

                time.sleep(0.1)
                self.assertEqual(power_calls, [])

                # 8. Overview cache invalidation immediately after POST /api/v1/storage/clean-shader-cache (dry_run=False)
                st_ov1, _ = c_b.request_json("GET", "/api/v1/overview")
                self.assertEqual(st_ov1, 200)
                self.assertNotEqual(st_b._cached_overviews, {})
                st_clean, clean_body = c_b.request_json(
                    "POST",
                    "/api/v1/storage/clean-shader-cache",
                    {"dry_run": False},
                    confirmed=True,
                )
                self.assertEqual(st_clean, 200, clean_body)
                self.assertEqual(st_b._cached_overviews, {})
            finally:
                srv_b.shutdown()
                srv_b.server_close()

    def test_round4_null_fast_startup_overview_non_admin_sd_ntfs_cross_proc_pair_active_catalog_badges_and_swift_spki(self) -> None:
        import shutil
        import subprocess

        from cryptography import x509
        from cryptography.hazmat.primitives import serialization

        import ally_companion.features.sd_formatter as _sdf_mod
        from ally_companion.api.pairing import PairingManager
        from ally_companion.api.tls import ensure_tls_identity, rotate_tls_identity

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tx = _PosixHandheldTransport(root / "handheld_r4", online=True)
            tx.sd_is_admin = False
            d_card_dir = root / "d_card_r4"
            c_stg_dir = root / "c_stg_r4"
            d_card_dir.mkdir(parents=True)
            c_stg_dir.mkdir(parents=True)
            (d_card_dir / "game_rom.bin").write_bytes(b"ROM_DATA_SAMPLE" * 16)

            cfg = CompanionConfig(mode="local_handheld", data_root=str(tx.backup_root))
            devices_file = root / "paired_r4.json"
            srv, st = create_mobile_server(
                role="handheld",
                bind_host="127.0.0.1",
                port=0,
                cfg=cfg,
                tls_dir=root / "tls_r4",
                devices_path=devices_file,
                transport_override=tx,
            )
            port = srv.server_address[1]
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            try:
                # 1. Cross-process PairingManager.start_pairing -> GET /api/v1/ping MUST report pair_active: True
                c_ping = _PinnedMobileClient(port, st.tls_identity.spki_sha256_b64url)
                st_p0, ping0 = c_ping.request_json("GET", "/api/v1/ping", signed=False)
                self.assertEqual(st_p0, 200)
                self.assertFalse(ping0["pair_active"])

                external_pm = PairingManager(
                    devices_path=devices_file,
                    device_id=st.pairing_manager.device_id,
                    device_name="ROG Ally X",
                    role="handheld",
                )
                ext_sess = external_pm.start_pairing(
                    spki_sha256_b64url=st.tls_identity.spki_sha256_b64url,
                    endpoints=[f"https://127.0.0.1:{port}"],
                )
                st_p1, ping1 = c_ping.request_json("GET", "/api/v1/ping", signed=False)
                self.assertEqual(st_p1, 200)
                self.assertTrue(ping1["pair_active"])

                client = _PinnedMobileClient(port, st.tls_identity.spki_sha256_b64url)
                client.pair(ext_sess.pairing_token)

                # 2. Real probe_hardware_and_diagnostics returning fast_startup_enabled: None MUST coerce to bool in /api/v1/overview
                orig_tx_py = tx.run_python

                def _unmocked_diag_py(script: str, timeout: int = 30) -> CommandResult:
                    if '"presets_current"' in script and '"disk_health"' in script:
                        proc = subprocess.run(
                            [sys.executable, "-X", "utf8", "-u", "-"],
                            input=script,
                            capture_output=True,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            timeout=timeout,
                            check=False,
                        )
                        return CommandResult(proc.returncode, proc.stdout, proc.stderr)
                    return orig_tx_py(script, timeout=timeout)

                with unittest.mock.patch.object(tx, "run_python", side_effect=_unmocked_diag_py):
                    st_ov, ov_body = client.request_json("GET", "/api/v1/overview?force=1")
                self.assertEqual(st_ov, 200, ov_body)
                self.assertIsInstance(ov_body["system"]["fast_startup_enabled"], bool)
                self.assertIs(ov_body["system"]["fast_startup_enabled"], False)
                self.assertIsInstance(ov_body["system"]["all_schemes_hibernate"], bool)

                # 3. Non-elevated (is_admin=False) POST /api/v1/storage/migrate-sd-ntfs:
                #    dry_run=True -> 200 structured preview with is_admin_available=False, can_proceed=False
                #    dry_run=False -> 403 ADMIN_REQUIRED
                orig_sdf = _sdf_mod.preview_or_migrate_sd_to_ntfs

                def _sandboxed_sdf(*a: Any, **kw: Any) -> dict[str, Any]:
                    kw["drive_root_overrides"] = {"C": str(c_stg_dir), "D": str(d_card_dir)}
                    return orig_sdf(*a, **kw)

                with unittest.mock.patch.object(_sdf_mod, "preview_or_migrate_sd_to_ntfs", side_effect=_sandboxed_sdf):
                    st_sdp, sdp_body = client.request_json(
                        "POST",
                        "/api/v1/storage/migrate-sd-ntfs",
                        {"drive": "D:", "staging_target": "internal_ssd", "dry_run": True},
                    )
                    self.assertEqual(st_sdp, 200, sdp_body)
                    self.assertIs(sdp_body["is_admin_available"], False)
                    self.assertIs(sdp_body["can_proceed"], False)
                    self.assertTrue(any("administrator rights" in w for w in sdp_body["warnings"]), sdp_body["warnings"])

                    st_sde, sde_body = client.request_json(
                        "POST",
                        "/api/v1/storage/migrate-sd-ntfs",
                        {
                            "drive": "D:",
                            "staging_target": "internal_ssd",
                            "confirm_token": "FORMAT-D-TO-NTFS",
                            "dry_run": False,
                        },
                        confirmed=True,
                    )
                    self.assertEqual(st_sde, 403, sde_body)
                    self.assertEqual(sde_body["error"]["code"], "ADMIN_REQUIRED")

                # 4. GET /api/v1/mods/catalog?adapter=Lovely (and Everest) normalizes badge values
                st_cat_l, cat_l = client.request_json("GET", "/api/v1/mods/catalog?adapter=Lovely")
                self.assertEqual(st_cat_l, 200, cat_l)
                self.assertTrue(any("Lovely" in it["name"] for it in cat_l["items"]), cat_l)
                st_cat_e, cat_e = client.request_json("GET", "/api/v1/mods/catalog?adapter=Everest")
                self.assertEqual(st_cat_e, 200, cat_e)
                self.assertTrue(any("Everest" in it["name"] for it in cat_e["items"]), cat_e)
            finally:
                srv.shutdown()
                srv.server_close()

            # 5. Cross-language X.509 SPKI SHA-256 test-vector verification (Python cryptography == Kotlin URL_SAFE DER == Swift SpkiExtractor)
            id_a = ensure_tls_identity(tls_dir=root / "tls_vec_a")
            id_b = rotate_tls_identity(tls_dir=root / "tls_vec_b", extra_hosts=["192.168.1.44", "rog-ally.local"])
            swift_src_path = Path(__file__).resolve().parents[1] / "mobile" / "modules" / "ally-tls" / "ios" / "AllyTlsModule.swift"
            swift_full = swift_src_path.read_text(encoding="utf-8")
            spki_enum_src = swift_full.split("private enum SpkiExtractor {", 1)[1].split(
                "private final class PinnedUrlSessionDelegate",
                1,
            )[0]
            swift_bin = shutil.which("swift") if sys.platform == "darwin" else None  # needs CryptoKit

            for ident in (id_a, id_b):
                cert_pem = ident.cert_path.read_bytes()
                cert_obj = x509.load_pem_x509_certificate(cert_pem)
                cert_der = cert_obj.public_bytes(serialization.Encoding.DER)
                spki_der = cert_obj.public_key().public_bytes(
                    serialization.Encoding.DER,
                    serialization.PublicFormat.SubjectPublicKeyInfo,
                )
                # Kotlin AllyTlsModule.kt equivalent: Base64(SHA-256(publicKey.encoded), URL_SAFE | NO_WRAP | NO_PADDING)
                kt_spki_b64url = base64.urlsafe_b64encode(hashlib.sha256(spki_der).digest()).rstrip(b"=").decode("ascii")
                self.assertEqual(kt_spki_b64url, ident.spki_sha256_b64url)
                self.assertIn(spki_der, cert_der)

                if swift_bin:
                    cert_der_b64 = base64.b64encode(cert_der).decode("ascii")
                    swift_harness = (
                        "import CryptoKit\nimport Foundation\nimport Security\n"
                        "private enum SpkiExtractor {\n"
                        + spki_enum_src
                        + f'\nlet der = Data(base64Encoded: "{cert_der_b64}")!\n'
                        "let cert = SecCertificateCreateWithData(nil, der as CFData)!\n"
                        "if let pin = SpkiExtractor.spkiSha256Base64Url(for: cert) {\n"
                        "  print(pin)\n"
                        "} else {\n"
                        "  fputs(\"SPKI_EXTRACT_NIL\\n\", stderr)\n"
                        "  exit(1)\n"
                        "}\n"
                    )
                    sw_res = subprocess.run(
                        [swift_bin, "-"],
                        input=swift_harness,
                        capture_output=True,
                        text=True,
                        timeout=30,
                        check=False,
                    )
                    self.assertEqual(sw_res.returncode, 0, sw_res.stderr or sw_res.stdout)
                    self.assertEqual(sw_res.stdout.strip(), ident.spki_sha256_b64url)

    def test_round5_bridge_and_catalog_clean_mod_archive_names_repeat_uploads_and_non_admin_preset_preview(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handheld_root = root / "remote_handheld"
            bridge_cfg_dir = root / "bridge_cfg"
            handheld_root.mkdir()
            bridge_cfg_dir.mkdir()

            class _BridgeRemoteTransport(_PosixHandheldTransport):
                mode_name = "remote_ssh"
                target_label = "Simulated Bridge SSH"

                def __init__(self, r: Path) -> None:
                    super().__init__(r)
                    self.valheim_dir = self.steam_root / "steamapps" / "common" / "Risk of Rain 2"
                    self.cp_dir = self.steam_root / "steamapps" / "common" / "Cyberpunk 2077"
                    (self.valheim_dir / "BepInEx" / "plugins").mkdir(parents=True, exist_ok=True)
                    (self.cp_dir / "bin" / "x64").mkdir(parents=True, exist_ok=True)
                    (self.valheim_dir / "Risk of Rain 2.exe").write_bytes(b"ror2-bin")
                    (self.cp_dir / "bin" / "x64" / "Cyberpunk2077.exe").write_bytes(b"cp-bin")
                    (self.steam_root / "steamapps" / "appmanifest_632360.acf").write_text(
                        '"AppState"\n{\n\t"appid"\t\t"632360"\n\t"name"\t\t"Risk of Rain 2"\n'
                        '\t"installdir"\t\t"Risk of Rain 2"\n\t"SizeOnDisk"\t\t"1024"\n}\n',
                        encoding="utf-8",
                    )
                    (self.steam_root / "steamapps" / "appmanifest_1091500.acf").write_text(
                        '"AppState"\n{\n\t"appid"\t\t"1091500"\n\t"name"\t\t"Cyberpunk 2077"\n'
                        '\t"installdir"\t\t"Cyberpunk 2077"\n\t"SizeOnDisk"\t\t"2048"\n}\n',
                        encoding="utf-8",
                    )

                def _extra_games(self) -> list[dict]:
                    return [
                        {
                            "store": "steam",
                            "id": "632360",
                            "name": "Risk of Rain 2",
                            "drive": "C",
                            "library": str(self.steam_root),
                            "installdir": "Risk of Rain 2",
                            "install_dir": str(self.valheim_dir),
                            "size_bytes": 1024,
                        },
                        {
                            "store": "steam",
                            "id": "1091500",
                            "name": "Cyberpunk 2077",
                            "drive": "C",
                            "library": str(self.steam_root),
                            "installdir": "Cyberpunk 2077",
                            "install_dir": str(self.cp_dir),
                            "size_bytes": 2048,
                        },
                    ]

                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    res = super().run_python(script, timeout=timeout)
                    if "probe_hardware_and_diagnostics" in script and res.ok:
                        obj = json.loads(res.stdout)
                        obj["games"] = list(obj.get("games") or []) + self._extra_games()
                        return CommandResult(0, json.dumps(obj), "")
                    return res

                def upload_file(
                    self,
                    local_path: str | Path,
                    remote_path: str,
                    *,
                    chunk_size: int = 262144,
                    progress_cb: Any = None,
                ) -> dict:
                    _ = (chunk_size, progress_cb)
                    dst = Path(remote_path)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(local_path, dst)
                    return {"ok": True, "sha256": sha256_file(dst).lower(), "bytes": dst.stat().st_size}

                def download_file(
                    self,
                    remote_path: str,
                    local_path: str | Path,
                    *,
                    chunk_size: int = 262144,
                    progress_cb: Any = None,
                ) -> dict:
                    _ = (chunk_size, progress_cb)
                    src = Path(remote_path)
                    if not src.is_file():
                        raise FileNotFoundError(remote_path)
                    dst = Path(local_path)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src, dst)
                    return {"ok": True, "sha256": sha256_file(dst).lower(), "bytes": dst.stat().st_size}

            tx = _BridgeRemoteTransport(handheld_root)
            bridge_cfg = CompanionConfig(
                mode="remote_ssh",
                host="192.168.1.45",
                ssh_user="Player",
                data_root=str(tx.backup_root),
            )

            # Force Mode B (is_local=False) in TransferManager so upcache_<id> and dl_<hex> bridge caches execute
            with unittest.mock.patch("ally_companion.api.transfers._is_posix_test_root", return_value=False):
                srv, st = create_mobile_server(
                    port=0,
                    role="bridge",
                    cfg=bridge_cfg,
                    tls_dir=bridge_cfg_dir / "tls",
                    devices_path=bridge_cfg_dir / "paired_devices.json",
                    bridge_staging_dir=bridge_cfg_dir / "staging",
                    transport_override=tx,
                )
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    sess = st.pairing_manager.start_pairing(
                        spki_sha256_b64url=st.tls_identity.spki_sha256_b64url,
                        endpoints=[f"https://127.0.0.1:{st.port}"],
                    )
                    client = _PinnedMobileClient(st.port, st.tls_identity.spki_sha256_b64url)
                    client.pair(sess.pairing_token)

                    def _upload_bytes(rel_p: str, payload_b: bytes) -> str:
                        sha_h = hashlib.sha256(payload_b).hexdigest()
                        st_init, init_b = client.request_json(
                            "POST",
                            "/api/v1/transfers/uploads",
                            {
                                "root": "inbox",
                                "rel_path": rel_p,
                                "total_bytes": len(payload_b),
                                "sha256": sha_h,
                                "overwrite": False,
                            },
                            confirmed=True,
                        )
                        self.assertEqual(st_init, 200, init_b)
                        uid = init_b["upload_id"]
                        st_ch, ch_b = client.put_chunk(uid, 0, payload_b)
                        self.assertEqual(st_ch, 200, ch_b)
                        st_cm, cm_b = client.request_json("POST", f"/api/v1/transfers/uploads/{uid}/complete", {})
                        self.assertEqual(st_cm, 200, cm_b)
                        self.assertFalse(cm_b["is_local"])
                        return uid

                    # (a1) Flat root-level BepInEx archive via Mode B upload cache (upcache_*) AND download cache (dl_*)
                    flat_buf = io.BytesIO()
                    with zipfile.ZipFile(flat_buf, "w") as zf:
                        zf.writestr("BepInExPlugin.dll", b"PLUGIN_DLL_V1")
                        zf.writestr("manifest.json", json.dumps({"name": "BepInExPlugin", "version_number": "1.0.0"}))
                    flat_bytes = flat_buf.getvalue()

                    uid1 = _upload_bytes("mod_uploads/run1_aa11/BepInExPlugin.zip", flat_bytes)
                    st_p1, prev1 = client.request_json(
                        "POST",
                        "/api/v1/mods/games/632360/install",
                        {"source": {"type": "upload", "upload_id": uid1}, "dry_run": True},
                    )
                    self.assertEqual(st_p1, 200, prev1)
                    self.assertEqual(prev1["archive_name"], "BepInExPlugin.zip")
                    self.assertFalse(prev1["archive_name"].startswith("upcache_"))
                    self.assertFalse(prev1["will_overwrite"])

                    st_i1, job1 = client.request_json(
                        "POST",
                        "/api/v1/mods/games/632360/install",
                        {"source": {"type": "upload", "upload_id": uid1}, "dry_run": False},
                        confirmed=True,
                    )
                    self.assertEqual(st_i1, 202, job1)
                    done1 = self._wait_for_job(client, job1["job_id"])
                    self.assertEqual(done1["status"], "completed", done1)
                    self.assertTrue((tx.valheim_dir / "BepInEx" / "plugins" / "BepInExPlugin" / "BepInExPlugin.dll").is_file())
                    plugin_dirs = [p.name for p in (tx.valheim_dir / "BepInEx" / "plugins").iterdir()]
                    self.assertEqual(plugin_dirs, ["BepInExPlugin"])
                    # Consumed mod_uploads staging file removed from remote Inbox
                    self.assertFalse((tx.backup_root / "Inbox" / "mod_uploads" / "run1_aa11" / "BepInExPlugin.zip").exists())

                    # (b) Second upload of exact same filename via ModsScreen mod_uploads/<nonce>/<name> pattern succeeds with overwrite=False
                    flat_v2_buf = io.BytesIO()
                    with zipfile.ZipFile(flat_v2_buf, "w") as zf:
                        zf.writestr("BepInExPlugin.dll", b"PLUGIN_DLL_V2")
                        zf.writestr("manifest.json", json.dumps({"name": "BepInExPlugin", "version_number": "2.0.0"}))
                    uid2 = _upload_bytes("mod_uploads/run2_bb22/BepInExPlugin.zip", flat_v2_buf.getvalue())

                    # Clear local_cache_path to exercise prepare_download (dl_<token>/BepInExPlugin.zip) fallback too
                    with st.transfer_manager._guard:
                        rec2 = st.transfer_manager._completed_uploads[uid2]
                        c2 = Path(str(rec2.get("local_cache_path") or ""))
                        if c2.is_file():
                            c2.unlink()
                        rec2["local_cache_path"] = ""

                    st_p2, prev2 = client.request_json(
                        "POST",
                        "/api/v1/mods/games/632360/install",
                        {"source": {"type": "upload", "upload_id": uid2}, "dry_run": True},
                    )
                    self.assertEqual(st_p2, 200, prev2)
                    self.assertEqual(prev2["archive_name"], "BepInExPlugin.zip")
                    self.assertFalse(prev2["archive_name"].startswith("dl_"))
                    self.assertTrue(prev2["will_overwrite"])

                    # (a2) Root-routed Cyberpunk 2077 archive via source={"type": "catalog"} has zero <url_hash>_ prefix
                    cp_buf = io.BytesIO()
                    with zipfile.ZipFile(cp_buf, "w") as zf:
                        zf.writestr("r6/scripts/CyberwareEx/main.reds", b"module CyberwareEx\n")
                    cp_bytes = cp_buf.getvalue()
                    cat_url = "https://github.com/psiberx/cp2077-cyberware-ex/releases/download/v1.7.2/CyberwareEx.zip"

                    class _FakeCatResp:
                        def __init__(self, payload: bytes, url: str) -> None:
                            self._bio = io.BytesIO(payload)
                            self._url = url

                        def read(self, n: int = -1) -> bytes:
                            return self._bio.read(n)

                        def geturl(self) -> str:
                            return self._url

                        def __enter__(self) -> Any:
                            return self

                        def __exit__(self, *_a: object) -> None:
                            return None

                    with unittest.mock.patch(
                        "ally_companion.api.handlers._open_catalog_url",
                        side_effect=lambda _req, timeout=30: _FakeCatResp(cp_bytes, cat_url),
                    ):
                        st_cp_p, cp_prev = client.request_json(
                            "POST",
                            "/api/v1/mods/games/1091500/install",
                            {"source": {"type": "catalog", "url": cat_url}, "dry_run": True},
                        )
                        self.assertEqual(st_cp_p, 200, cp_prev)
                        self.assertEqual(cp_prev["archive_name"], "CyberwareEx.zip")
                        self.assertEqual(cp_prev["mod_name"], "CyberwareEx")

                        st_cp_i, cp_job = client.request_json(
                            "POST",
                            "/api/v1/mods/games/1091500/install",
                            {"source": {"type": "catalog", "url": cat_url}, "dry_run": False},
                            confirmed=True,
                        )
                        self.assertEqual(st_cp_i, 202, cp_job)
                        cp_done = self._wait_for_job(client, cp_job["job_id"])
                        self.assertEqual(cp_done["status"], "completed", cp_done)
                        self.assertTrue((tx.cp_dir / ".ally_companion_mods" / "CyberwareEx.json").is_file())
                        tracked_jsons = [p.name for p in (tx.cp_dir / ".ally_companion_mods").glob("*.json")]
                        self.assertEqual(tracked_jsons, ["CyberwareEx.json"])

                        st_cp_p2, cp_prev2 = client.request_json(
                            "POST",
                            "/api/v1/mods/games/1091500/install",
                            {"source": {"type": "catalog", "url": cat_url}, "dry_run": True},
                        )
                        self.assertEqual(st_cp_p2, 200, cp_prev2)
                        self.assertTrue(cp_prev2["will_overwrite"])

                    # (c) Non-elevated (is_admin=False) POST /api/v1/presets/apply dry_run=True returns can_proceed=False
                    with unittest.mock.patch(
                        "ally_companion.api.handlers.inspect_presets",
                        return_value={"is_admin": False, "fast_startup_enabled": True, "all_schemes_hibernate": False},
                    ):
                        st_pr_adm, pr_adm = client.request_json(
                            "POST",
                            "/api/v1/presets/apply",
                            {"preset_id": "disable_fast_startup", "dry_run": True},
                        )
                        self.assertEqual(st_pr_adm, 200, pr_adm)
                        self.assertIs(pr_adm["requires_admin"], True)
                        self.assertIs(pr_adm["can_proceed"], False)

                        st_pr_std, pr_std = client.request_json(
                            "POST",
                            "/api/v1/presets/apply",
                            {"preset_id": "hibernate_on_power_button", "dry_run": True},
                        )
                        self.assertEqual(st_pr_std, 200, pr_std)
                        self.assertIs(pr_std["requires_admin"], False)
                        self.assertIs(pr_std["can_proceed"], True)
                finally:
                    srv.shutdown()
                    srv.server_close()


if __name__ == "__main__":
    unittest.main()
