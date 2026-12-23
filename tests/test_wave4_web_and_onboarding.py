import hashlib
import importlib.util
import io
import json
import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ally_companion.__main__ import build_arg_parser
from ally_companion.config import CompanionConfig
from ally_companion.discovery.paths import DiscoveredEnvironment
from ally_companion.pairing_wizard import (
    TemporaryPinPairingServer,
    build_handheld_Bootstrap_bundle,
    complete_pin_pairing,
    ensure_companion_ssh_key,
    export_sanitized_config,
    import_config_json,
    run_local_preflight,
    validate_openssh_public_key,
)
from ally_companion.safety import SafetyViolationError, sha256_file
from ally_companion.transport.base import CommandResult
from ally_companion.web.server import create_server

REPO_ROOT = Path(__file__).resolve().parents[1]


class _PosixHandheldTransport:
    """Executes real Python scripts and chunked file transfers inside a temporary POSIX directory."""

    mode_name = "fake_posix"
    target_label = "Test Handheld"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.user_profile = root / "Users" / "Player"
        self.backup_root = root / "AllyCompanion"
        self.emu_root = root / "Emulation"
        self.steam_root = root / "Steam"
        for d in (
            self.user_profile / "Downloads",
            self.user_profile / "Pictures" / "Screenshots",
            self.backup_root / "Inbox",
            self.backup_root / "Saves",
            self.emu_root / "roms",
            self.steam_root / "steamapps" / "common" / "Stardew Valley",
        ):
            d.mkdir(parents=True, exist_ok=True)

    def probe(self) -> dict:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        if "Get-Process" in script:
            return CommandResult(0, "explorer", "")
        return CommandResult(0, "{}", "")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        if "DISCOVER_ENVIRONMENT" in script or '"volumes": vols' in script or "steam_libraries" in script and "vols = []" in script:
            env_payload = {
                "username": "Player",
                "user_profile": str(self.user_profile),
                "steam_path": str(self.steam_root),
                "steam_libraries": [str(self.steam_root)],
                "xbox_roots": [],
                "epic_roots": [],
                "gog_roots": [],
                "emulation_roots": [str(self.emu_root)],
                "volumes": [
                    {
                        "letter": "C",
                        "root": str(self.root),
                        "fs": "NTFS",
                        "label": "OS",
                        "free_bytes": 50 * 1024**3,
                        "total_bytes": 100 * 1024**3,
                    }
                ],
            }
            if "probe_hardware_and_diagnostics" in script:
                return CommandResult(
                    0,
                    json.dumps({
                        "hardware": {
                            "manufacturer": "ASUSTeK COMPUTER INC.",
                            "model": "ROG Ally X RC72LA_RC72LA",
                            "total_ram_gb": 24.0,
                            "os_caption": "Windows 11 Home",
                        },
                        "environment": env_payload,
                        "system": {
                            "battery_percent": 90,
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
                                "install_dir": str(self.steam_root / "steamapps" / "common" / "Stardew Valley"),
                                "size_bytes": 1024,
                            }
                        ],
                        "streaming_detected": {"moonlight": True, "chiaki_ng": True},
                    }),
                    "",
                )
            return CommandResult(0, json.dumps(env_payload), "")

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

    def upload_file(
        self,
        local_path: str | Path,
        remote_path: str,
        *,
        chunk_size: int = 262144,
        progress_cb=None,
    ) -> dict:
        src = Path(local_path)
        dst = Path(remote_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        size = int(dst.stat().st_size)
        if callable(progress_cb):
            progress_cb(size, size)
        return {"ok": True, "bytes": size, "sha256": sha256_file(dst)}

    def download_file(
        self,
        remote_path: str,
        local_path: str | Path,
        *,
        chunk_size: int = 262144,
        progress_cb=None,
    ) -> dict:
        src = Path(remote_path)
        dst = Path(local_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        size = int(dst.stat().st_size)
        if callable(progress_cb):
            progress_cb(size, size)
        return {"ok": True, "bytes": size, "sha256": sha256_file(dst)}


class TestWave4WebAndOnboarding(unittest.TestCase):
    def test_32_thread_concurrent_http_burst_with_realistic_origin_and_referer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ssh_tmp = Path(tmp) / "ssh"
            cfg_tmp = Path(tmp) / "cfg"
            prev_cfg = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(cfg_tmp)
            server, state = create_server(
                port=0,
                demo=True,
                cfg=CompanionConfig(),
                ssh_dir=ssh_tmp,
            )
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()
            base_url = f"http://127.0.0.1:{state.port}"

            endpoints = [
                ("GET", "/", None),
                ("GET", "/api/overview", None),
                ("GET", "/api/setup/preflight", None),
                ("GET", "/api/mods/games", None),
                ("GET", "/api/mods/installed?adapter=smapi", None),
                ("GET", "/api/mods/catalog?adapter=smapi", None),
                ("GET", "/api/mods/guides", None),
                ("GET", "/api/saves/snapshots", None),
                ("GET", "/api/saves/cloud-check", None),
                ("POST", "/api/saves/backup", {"dry_run": True}),
                ("GET", "/api/storage/games", None),
                ("POST", "/api/storage/move", {"appid": "413150", "dest_drive": "D", "dry_run": True}),
                ("POST", "/api/storage/clean-caches", {"dry_run": True}),
                ("GET", "/api/transfer/roots", None),
                ("GET", "/api/emudeck/audit", None),
                ("GET", "/api/controller/status", None),
            ]

            barrier = threading.Barrier(32)
            errors: list[str] = []
            statuses: list[int] = []
            guard = threading.Lock()

            def _worker(idx: int) -> None:
                method, ep, payload = endpoints[idx % len(endpoints)]
                headers = {
                    "Origin": base_url,
                    "Referer": f"{base_url}/?section=burst_{idx}",
                }
                if ep == "/":
                    headers["Cookie"] = f"{state.session_cookie_name}={state._session_cookie}"
                else:
                    headers["X-Ally-Token"] = state.token
                body_bytes = None
                if payload is not None:
                    headers["Content-Type"] = "application/json"
                    body_bytes = json.dumps(payload).encode("utf-8")
                req = urllib.request.Request(
                    f"{base_url}{ep}",
                    data=body_bytes,
                    headers=headers,
                    method=method,
                )
                try:
                    barrier.wait(timeout=10)
                    with urllib.request.urlopen(req, timeout=15) as resp:
                        raw = resp.read()
                        csp = resp.headers.get("Content-Security-Policy", "")
                        nosniff = resp.headers.get("X-Content-Type-Options", "")
                        with guard:
                            statuses.append(resp.status)
                            if resp.status != 200:
                                errors.append(f"Thread {idx} ({ep}) status {resp.status}")
                            if "frame-ancestors 'none'" not in csp or nosniff != "nosniff":
                                errors.append(f"Thread {idx} ({ep}) missing CSP/nosniff headers")
                            if not raw:
                                errors.append(f"Thread {idx} ({ep}) returned empty body")
                except Exception as exc:  # noqa: BLE001
                    with guard:
                        errors.append(f"Thread {idx} ({ep}) failed: {exc}")

            try:
                threads = [threading.Thread(target=_worker, args=(i,)) for i in range(32)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=20)

                self.assertEqual(errors, [])
                self.assertEqual(len(statuses), 32)
                self.assertTrue(all(code == 200 for code in statuses))
            finally:
                server.shutdown()
                server.server_close()
                if prev_cfg is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg

    def test_streamed_transfer_fomod_staging_csrf_and_masked_nexus_key(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "cfg"
            prev_cfg = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(cfg_dir)

            posix_tx = _PosixHandheldTransport(root / "handheld")
            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(posix_tx.steam_root),
                steam_libraries=[str(posix_tx.steam_root)],
                xbox_roots=[],
                emulation_roots=[str(posix_tx.emu_root)],
                volumes=[
                    {
                        "letter": "C",
                        "root": str(posix_tx.root),
                        "fs": "NTFS",
                        "label": "OS",
                        "free_bytes": 50 * 1024**3,
                        "total_bytes": 100 * 1024**3,
                    }
                ],
                backup_root=str(posix_tx.backup_root),
                user_profile=str(posix_tx.user_profile),
            )
            cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.50", data_root=str(posix_tx.backup_root))
            server, state = create_server(
                port=0,
                demo=False,
                cfg=cfg,
                ssh_dir=root / "ssh",
                transport_override=posix_tx,
            )
            srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
            srv_thread.start()
            base_url = f"http://127.0.0.1:{state.port}"

            try:
                with (
                    mock.patch("ally_companion.features.transfers.discover_environment", return_value=fake_env),
                    mock.patch("ally_companion.features.mods.engines.discover_environment", return_value=fake_env),
                ):
                    # 1. Streamed upload rejects missing token (401) and cross-origin Referer (403)
                    payload_bytes = (b"ALLY_STREAM_CHUNK_" * 25000) + os.urandom(512)
                    expected_sha = hashlib.sha256(payload_bytes).hexdigest()

                    req_no_tok = urllib.request.Request(
                        f"{base_url}/api/transfer/upload",
                        data=b"abc",
                        headers={"X-File-Name": "demo.bin", "X-Root-Id": "inbox"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_401:
                        urllib.request.urlopen(req_no_tok)
                    self.assertEqual(ctx_401.exception.code, 401)
                    ctx_401.exception.close()

                    req_bad_ref = urllib.request.Request(
                        f"{base_url}/api/transfer/upload",
                        data=b"abc",
                        headers={
                            "X-Ally-Token": state.token,
                            "Referer": "http://attacker.example:8765/",
                            "X-File-Name": "demo.bin",
                            "X-Root-Id": "inbox",
                        },
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_403:
                        urllib.request.urlopen(req_bad_ref)
                    self.assertEqual(ctx_403.exception.code, 403)
                    ctx_403.exception.close()

                    # 2. Tampered expected SHA-256 aborts upload with 400
                    req_tamper = urllib.request.Request(
                        f"{base_url}/api/transfer/upload",
                        data=payload_bytes,
                        headers={
                            "X-Ally-Token": state.token,
                            "X-File-Name": "tampered.bin",
                            "X-Root-Id": "inbox",
                            "X-Expected-Sha256": "0" * 64,
                        },
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_sha:
                        urllib.request.urlopen(req_tamper)
                    self.assertEqual(ctx_sha.exception.code, 400)
                    ctx_sha.exception.close()
                    self.assertFalse((posix_tx.backup_root / "Inbox" / "tampered.bin").exists())

                    # 3. Valid streamed upload + directory list + verified download
                    req_up = urllib.request.Request(
                        f"{base_url}/api/transfer/upload",
                        data=payload_bytes,
                        headers={
                            "X-Ally-Token": state.token,
                            "Origin": base_url,
                            "X-File-Name": "capture_pack.bin",
                            "X-Root-Id": "inbox",
                            "X-Expected-Sha256": expected_sha,
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req_up) as resp_up:
                        up_json = json.loads(resp_up.read().decode("utf-8"))
                    self.assertTrue(up_json["ok"])
                    self.assertEqual(up_json["sha256"], expected_sha)
                    self.assertEqual(
                        (posix_tx.backup_root / "Inbox" / "capture_pack.bin").read_bytes(),
                        payload_bytes,
                    )

                    req_get = urllib.request.Request(
                        f"{base_url}/api/transfer/fetch",
                        data=json.dumps({"root_id": "inbox", "rel_path": "capture_pack.bin"}).encode(),
                        headers={"X-Ally-Token": state.token, "Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(req_get) as resp_get:
                        get_id = json.loads(resp_get.read())["job"]["job_id"]
                    deadline = time.monotonic() + 20
                    while state.job_manager.get(get_id).status in ("queued", "running") and time.monotonic() < deadline:
                        time.sleep(0.02)
                    ticket = state.job_manager.get(get_id).result["ticket"]
                    req_dl = urllib.request.Request(
                        f"{base_url}/api/transfer/ready?ticket={ticket}",
                        headers={"Cookie": f"{state.session_cookie_name}={state._session_cookie}"},
                    )
                    with urllib.request.urlopen(req_dl) as resp_dl:
                        dl_bytes = resp_dl.read()
                        dl_sha_hdr = resp_dl.headers.get("X-SHA256")
                    self.assertEqual(dl_bytes, payload_bytes)
                    self.assertEqual(dl_sha_hdr, expected_sha)

                    # 4. Streamed FOMOD archive stage + multi-step selection install over HTTP
                    fomod_buf = io.BytesIO()
                    with zipfile.ZipFile(fomod_buf, "w") as zf:
                        zf.writestr("Core/manifest.json", '{"Name":"DemoFomod","UniqueID":"Author.Demo"}')
                        zf.writestr("OptionDark/theme.txt", "dark-ui")
                        zf.writestr("OptionLight/theme.txt", "light-ui")
                        zf.writestr(
                            "fomod/ModuleConfig.xml",
                            '<config><moduleName>Theme Pack</moduleName>'
                            '<requiredInstallFiles><folder source="Core" destination="DemoFomod"/></requiredInstallFiles>'
                            '<installSteps><installStep name="Visual Theme"><optionalFileGroups>'
                            '<group name="Palette" type="SelectExactlyOne"><plugins>'
                            '<plugin name="Light"><description>Bright</description><files><folder source="OptionLight" destination="DemoFomod"/></files></plugin>'
                            '<plugin name="Dark"><description>Calm dark</description><files><folder source="OptionDark" destination="DemoFomod"/></files></plugin>'
                            "</plugins></group></optionalFileGroups></installStep></installSteps></config>",
                        )
                    game_dir = str(posix_tx.steam_root / "steamapps" / "common" / "Stardew Valley")
                    req_stage = urllib.request.Request(
                        f"{base_url}/api/mods/stage",
                        data=fomod_buf.getvalue(),
                        headers={
                            "X-Ally-Token": state.token,
                            "X-File-Name": "ThemePack.zip",
                            "X-Game-Id": "413150",
                            "X-Game-Name": "Stardew Valley",
                            "X-Install-Dir": game_dir,
                            "X-Adapter": "smapi",
                        },
                        method="POST",
                    )
                    with urllib.request.urlopen(req_stage) as resp_stage:
                        stage_out = json.loads(resp_stage.read().decode("utf-8"))
                    self.assertTrue(stage_out["has_fomod"])
                    self.assertEqual(stage_out["fomod"]["module_name"], "Theme Pack")

                    req_fin = urllib.request.Request(
                        f"{base_url}/api/mods/install-staged",
                        data=json.dumps({
                            "stage_id": stage_out["stage_id"],
                            "game_id": "413150",
                            "game_name": "Stardew Valley",
                            "install_dir": game_dir,
                            "adapter": "smapi",
                            "fomod_selections": {"0:0": ["Dark"]},
                            "dry_run": False,
                        }).encode("utf-8"),
                        headers={"X-Ally-Token": state.token, "Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req_fin) as resp_fin:
                        fin_out = json.loads(resp_fin.read().decode("utf-8"))
                    self.assertTrue(fin_out["ok"])
                    installed_theme = Path(game_dir) / "Mods" / "DemoFomod" / "theme.txt"
                    self.assertEqual(installed_theme.read_text(encoding="utf-8"), "dark-ui")

                # 5. Nexus API key masking & sanitized export/import
                fake_nexus_secret = "nxpartAlpha--nxpartSecretMiddle--nxpart9876"
                req_save_key = urllib.request.Request(
                    f"{base_url}/api/config",
                    data=json.dumps({"nexus_api_key": fake_nexus_secret}).encode("utf-8"),
                    headers={"X-Ally-Token": state.token, "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_save_key) as resp_sk:
                    sk_raw = resp_sk.read().decode("utf-8")
                self.assertNotIn("nxpartSecretMiddle", sk_raw)

                req_ov = urllib.request.Request(
                    f"{base_url}/api/overview?force=1",
                    headers={"X-Ally-Token": state.token},
                )
                with urllib.request.urlopen(req_ov) as resp_ov:
                    ov_raw = resp_ov.read().decode("utf-8")
                self.assertNotIn("nxpartSecretMiddle", ov_raw)
                ov_json = json.loads(ov_raw)
                self.assertTrue(ov_json["config"]["nexus_api_key_configured"])
                self.assertEqual(ov_json["config"]["nexus_api_key_masked"], "nxp...9876")

                req_exp = urllib.request.Request(
                    f"{base_url}/api/config/export",
                    headers={"X-Ally-Token": state.token},
                )
                with urllib.request.urlopen(req_exp) as resp_exp:
                    exp_raw = resp_exp.read().decode("utf-8")
                self.assertNotIn("nxpartSecretMiddle", exp_raw)
                exp_obj = json.loads(exp_raw)
                self.assertEqual(exp_obj["nexus_api_key"], "")

                # Re-importing sanitized export preserves existing in-memory personal Nexus key
                exp_obj["host"] = "192.168.1.77"
                req_imp = urllib.request.Request(
                    f"{base_url}/api/config/import",
                    data=json.dumps({"raw_json": json.dumps(exp_obj)}).encode("utf-8"),
                    headers={"X-Ally-Token": state.token, "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req_imp) as resp_imp:
                    self.assertEqual(resp_imp.status, 200)
                self.assertEqual(state.config.host, "192.168.1.77")
                self.assertEqual(state.config.nexus_api_key, fake_nexus_secret)
            finally:
                server.shutdown()
                server.server_close()
                if prev_cfg is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg

    def test_pairing_wizard_preflight_keygen_bootstrap_zip_and_pin_exchange(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ssh_dir = root / "ssh_temp"
            cfg_dir = root / "cfg_temp"
            prev_cfg = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(cfg_dir)

            try:
                sample_ts = json.dumps({
                    "BackendState": "Running",
                    "Peer": {
                        "node1": {
                            "HostName": "livingroom-ally-x",
                            "DNSName": "livingroom-ally-x.tailnet.ts.net.",
                            "OS": "windows",
                            "TailscaleIPs": ["100.64.12.34"],
                            "Online": True,
                        },
                        "node2": {
                            "HostName": "linux-nas",
                            "DNSName": "linux-nas.tailnet.ts.net.",
                            "OS": "linux",
                            "TailscaleIPs": ["100.64.12.99"],
                            "Online": True,
                        },
                    },
                })
                pf_before = run_local_preflight(
                    CompanionConfig(),
                    ssh_dir=ssh_dir,
                    tailscale_json_override=sample_ts,
                )
                self.assertTrue(pf_before["python"]["ok"])
                self.assertFalse(pf_before["pairing_key"]["exists"])
                self.assertEqual(len(pf_before["network"]["tailscale_peers"]), 1)
                self.assertEqual(pf_before["network"]["tailscale_peers"][0]["ip"], "100.64.12.34")

                key_out = ensure_companion_ssh_key(ssh_dir=ssh_dir)
                self.assertTrue(key_out["created"])
                priv_file = Path(key_out["key_path"])
                self.assertTrue(priv_file.is_file())
                priv_pem = priv_file.read_text(encoding="utf-8")
                self.assertIn("PRIVATE KEY", priv_pem)

                # Private key material must NEVER appear in returned JSON payloads
                self.assertNotIn("PRIVATE KEY", json.dumps(key_out))
                pf_after = run_local_preflight(CompanionConfig(), ssh_dir=ssh_dir, tailscale_json_override="{}")
                self.assertTrue(pf_after["pairing_key"]["exists"])
                self.assertNotIn("PRIVATE KEY", json.dumps(pf_after))

                with self.assertRaises(SafetyViolationError):
                    validate_openssh_public_key(priv_pem)

                # Bootstrap zip integrity check (default include_local_app=True + minimal include_local_app=False)
                bundle_bytes = build_handheld_Bootstrap_bundle(
                    key_out["public_key"],
                    allowed_subnet="192.168.50.0/24",
                    include_tailscale=True,
                )
                with zipfile.ZipFile(io.BytesIO(bundle_bytes), "r") as zf:
                    self.assertIsNone(zf.testzip())
                    self.assertEqual(
                        sorted(zf.namelist()),
                        [
                            "1-Double-Click-To-Pair-Handheld.cmd",
                            "AllyCompanion-LocalApp.zip",
                            "Install-Handheld-LocalApp.ps1",
                            "Setup-Handheld-Remote.ps1",
                        ],
                    )
                    cmd_txt = zf.read("1-Double-Click-To-Pair-Handheld.cmd").decode("utf-8")
                    ps1_txt = zf.read("Setup-Handheld-Remote.ps1").decode("utf-8")
                    inst_ps1 = zf.read("Install-Handheld-LocalApp.ps1").decode("utf-8")
                    self.assertIn("-Verb RunAs", cmd_txt)
                    self.assertIn("-InstallPython", cmd_txt)
                    self.assertIn("Install-Handheld-LocalApp.ps1", cmd_txt)
                    self.assertIn("192.168.50.0/24", cmd_txt)
                    self.assertIn(key_out["public_key"], ps1_txt)
                    self.assertIn("sshd.exe", ps1_txt)
                    self.assertIn("-Profile Private", ps1_txt)
                    self.assertIn("local_handheld", inst_ps1)
                    self.assertNotIn("BEGIN OPENSSH PRIVATE KEY", ps1_txt)
                    self.assertNotIn(priv_pem.strip(), ps1_txt)

                minimal_bundle = build_handheld_Bootstrap_bundle(
                    key_out["public_key"],
                    allowed_subnet="192.168.50.0/24",
                    include_tailscale=True,
                    include_local_app=False,
                )
                with zipfile.ZipFile(io.BytesIO(minimal_bundle), "r") as zf_min:
                    self.assertEqual(
                        sorted(zf_min.namelist()),
                        ["1-Double-Click-To-Pair-Handheld.cmd", "Setup-Handheld-Remote.ps1"],
                    )

                # PIN lockout after 3 bad attempts
                lock_srv = TemporaryPinPairingServer(
                    bind_host="127.0.0.1",
                    port=0,
                    ttl_seconds=30,
                    max_attempts=3,
                    pin="482915",
                    apply_key_callback=lambda pub, _sub, _ts: {"ok": True, "ssh_user": "Player", "hostname": "ALLY-LOCK"},
                )
                lock_srv.start_background()
                try:
                    insecure_tls = ssl.create_default_context()
                    insecure_tls.check_hostname = False
                    insecure_tls.verify_mode = ssl.CERT_NONE
                    with urllib.request.urlopen(
                        f"https://127.0.0.1:{lock_srv.port}/pair/info", context=insecure_tls
                    ) as info_resp:
                        info_raw = info_resp.read().decode("utf-8")
                    self.assertNotIn("482915", info_raw)

                    for _ in range(3):
                        with self.assertRaises(SafetyViolationError):
                            complete_pin_pairing(
                                CompanionConfig(),
                                handheld_host="127.0.0.1",
                                pin="000000",
                                pair_port=lock_srv.port,
                                ssh_dir=ssh_dir,
                                save_to_disk=False,
                            )
                    # Only the guessing address is locked out, and even the right PIN no longer helps it.
                    with self.assertRaisesRegex(SafetyViolationError, "Maximum PIN attempts"):
                        complete_pin_pairing(
                            CompanionConfig(),
                            handheld_host="127.0.0.1",
                            pin="482915",
                            pair_port=lock_srv.port,
                            ssh_dir=ssh_dir,
                            save_to_disk=False,
                        )
                finally:
                    lock_srv.stop()

                # Valid 6-digit PIN exchange writes config.json and delivers only .pub
                received_keys: list[str] = []
                codes: list[str] = []

                def _mock_apply(pub: str, _sub: str, _ts: bool) -> dict:
                    received_keys.append(pub)
                    return {"ok": True, "ssh_user": "PlayerAccount", "hostname": "ROG-ALLY-TEST"}

                ok_srv = TemporaryPinPairingServer(
                    bind_host="127.0.0.1",
                    port=0,
                    ttl_seconds=30,
                    pin="739204",
                    apply_key_callback=_mock_apply,
                    confirm_callback=lambda code, _ip: codes.append(code) or True,
                )
                ok_srv.start_background()
                try:
                    live_cfg = CompanionConfig()
                    pair_res = complete_pin_pairing(
                        live_cfg,
                        handheld_host="127.0.0.1",
                        pin="739204",
                        pair_port=ok_srv.port,
                        ssh_dir=ssh_dir,
                        probe_fn=lambda _c: {"ok": True, "mode": "remote_ssh"},
                        confirm_callback=lambda code: codes.append(code) or True,
                    )
                    self.assertTrue(pair_res["ok"])
                    self.assertEqual(len(codes), 2)
                    self.assertEqual(codes[0], codes[1])
                    self.assertEqual(received_keys, [key_out["public_key"]])
                    self.assertEqual(live_cfg.ssh_user, "PlayerAccount")
                    self.assertTrue((cfg_dir / "config.json").is_file())
                finally:
                    ok_srv.stop()

                # Config export & malicious import rejection
                sanitized = export_sanitized_config(live_cfg)
                reimported = import_config_json(json.dumps(sanitized))
                self.assertEqual(reimported.ssh_user, "PlayerAccount")
                with self.assertRaises(SafetyViolationError):
                    import_config_json('{"mode":"remote_ssh","host":"-oProxyCommand=calc.exe"}')
            finally:
                if prev_cfg is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg

    def test_macos_app_packaging_and_cli_subcommands(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "build_macos_app",
            REPO_ROOT / "packaging" / "build_macos_app.py",
        )
        assert spec and spec.loader
        pkg_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pkg_mod)

        with tempfile.TemporaryDirectory() as tmp:
            out = pkg_mod.build_macos_app_bundle(tmp, repo_root=REPO_ROOT, stage_dmg_folder=True)
            self.assertTrue(out["ok"])
            plist_p = Path(out["plist_path"])
            launcher_p = Path(out["launcher_path"])
            icns_p = Path(out["icns_path"])
            self.assertTrue(plist_p.is_file())
            self.assertTrue(launcher_p.is_file())
            self.assertTrue(os.access(launcher_p, os.X_OK))
            self.assertEqual(icns_p.read_bytes()[:4], b"icns")
            self.assertTrue((Path(out["dmg_staging_path"]) / "Ally Companion.app").is_dir())

            plutil_bin = shutil.which("plutil")
            if plutil_bin:
                lint = subprocess.run(
                    [plutil_bin, "-lint", str(plist_p)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(lint.returncode, 0, lint.stderr or lint.stdout)

        # Verify all Wave 4 CLI subcommands parse cleanly
        parser = build_arg_parser()
        for argv in (
            ["web", "--port", "8799", "--app", "--demo", "--setup-wizard"],
            ["doctor"],
            ["pair-host", "--port", "8766", "--timeout", "120"],
            ["backup-saves", "--cloud-check"],
            ["storage", "list"],
            ["storage", "move", "413150", "D"],
            ["storage", "archive", "413150", "D"],
            ["storage", "restore", "413150", "--dest-drive", "C"],
            ["storage", "clean-caches"],
            ["mods", "games"],
            ["mods", "list", "--game", "413150"],
            ["mods", "install", "mod.zip", "--game", "413150"],
            ["mods", "toggle", "UIInfoSuite2", "--game", "413150"],
            ["mods", "remove", "UIInfoSuite2", "--game", "413150"],
            ["mods", "rollback", "20261221_remove_UIInfoSuite2"],
            ["preset", "hibernate_on_power_button"],
        ):
            ns = parser.parse_args(argv)
            self.assertIsNotNone(ns.cmd)

    def test_round4_device_profile_lifecycle_removal_demo_exit_and_apostrophe_safe_uac_bootstrap(self) -> None:
        import base64
        import http.client
        import struct
        import threading

        from ally_companion.pairing_wizard import build_handheld_bootstrap_bundle

        # 1. 1-Double-Click-To-Pair-Handheld.cmd must elevate via $env:ALLY_SELF_CMD without raw '%~f0' inside -Command
        ed25519_wire = struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32) + (b"\x42" * 32)
        valid_pub = f"ssh-ed25519 {base64.b64encode(ed25519_wire).decode('ascii')} ally-companion-test"
        bundle_bytes = build_handheld_bootstrap_bundle(
            pubkey=valid_pub,
            include_local_app=False,
        )
        with zipfile.ZipFile(io.BytesIO(bundle_bytes), "r") as zf:
            cmd_entry = next(n for n in zf.namelist() if n.endswith("1-Double-Click-To-Pair-Handheld.cmd"))
            cmd_text = zf.read(cmd_entry).decode("utf-8")
        self.assertIn('set "ALLY_SELF_CMD=%~f0"', cmd_text)
        self.assertIn("$env:ALLY_SELF_CMD", cmd_text)
        self.assertNotIn("'%~f0'", cmd_text)

        # 2. Device profile lifecycle across fresh POST /api/config, sole local_handheld removal, and demo_mode exit
        prev_cfg = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = tmp
            try:
                srv, st = create_server(port=0, demo=True, cfg=CompanionConfig())
                port = st.port
                tok = st.token
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    def _req(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                        try:
                            headers = {
                                "X-Ally-Token": tok,
                                "Origin": f"http://127.0.0.1:{port}",
                            }
                            payload = None
                            if body is not None:
                                payload = json.dumps(body).encode("utf-8")
                                headers["Content-Type"] = "application/json"
                            conn.request(method, path, body=payload, headers=headers)
                            resp = conn.getresponse()
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                        finally:
                            conn.close()

                    # (a) Fresh POST /api/config populates active_device_id == devices[0]['id']
                    st_c, c_res = _req(
                        "POST",
                        "/api/config",
                        {"mode": "remote_ssh", "host": "192.168.1.45", "ssh_user": "gamer", "ssh_key": ""},
                    )
                    self.assertEqual(st_c, 200, c_res)
                    devs = c_res["config"]["devices"]
                    self.assertEqual(len(devs), 1)
                    self.assertEqual(c_res["config"]["active_device_id"], devs[0]["id"])

                    # Removing that wizard-configured profile clears devices to [] permanently
                    st_rm1, rm1 = _req("POST", "/api/devices/remove", {"device_id": devs[0]["id"]})
                    self.assertEqual(st_rm1, 200, rm1)
                    self.assertEqual(rm1["config"]["devices"], [])
                    self.assertEqual(rm1["config"]["active_device_id"], "")
                    self.assertEqual(st.config.get_devices(), [])

                    # (b) Sole local_handheld profile removal resets devices to [] without resurrecting 'local-handheld'
                    with mock.patch(
                        "ally_companion.web.server._can_host_run_local_handheld_mode",
                        return_value=True,
                    ):
                        st_loc, loc_res = _req(
                            "POST",
                            "/api/devices/upsert",
                            {"id": "local-ally", "name": "My Handheld", "mode": "local_handheld", "activate": True},
                        )
                    self.assertEqual(st_loc, 200, loc_res)
                    self.assertEqual(loc_res["config"]["active_device_id"], "local-ally")
                    st_rm2, rm2 = _req("POST", "/api/devices/remove", {"device_id": "local-ally"})
                    self.assertEqual(st_rm2, 200, rm2)
                    self.assertEqual(rm2["config"]["devices"], [])
                    self.assertEqual(st.config.get_devices(), [])

                    # (c) POST /api/devices/upsert (activate=True) and POST /api/config/import exit demo_mode
                    st.demo_mode = True
                    st_up, _ = _req(
                        "POST",
                        "/api/devices/upsert",
                        {"name": "Living Room Handheld", "mode": "remote_ssh", "host": "192.168.1.77", "activate": True},
                    )
                    self.assertEqual(st_up, 200)
                    self.assertFalse(st.demo_mode)

                    st.demo_mode = True
                    st_imp, imp_res = _req(
                        "POST",
                        "/api/config/import",
                        {"raw_json": json.dumps({"mode": "remote_ssh", "host": "192.168.1.88", "ssh_user": "player"})},
                    )
                    self.assertEqual(st_imp, 200, imp_res)
                    self.assertFalse(st.demo_mode)
                    self.assertEqual(len(imp_res["config"]["devices"]), 1)
                    self.assertEqual(imp_res["config"]["active_device_id"], imp_res["config"]["devices"][0]["id"])
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                if prev_cfg is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg

    def test_round5_household_handheld_profiles_upsert_preserves_and_inherits_ssh_key(self) -> None:
        import http.client

        with tempfile.TemporaryDirectory() as tmp_dir:
            root = Path(tmp_dir)
            cfg_dir_tmp = root / "cfg"
            ssh_dir_tmp = root / "ssh"
            cfg_dir_tmp.mkdir()
            ssh_dir_tmp.mkdir()
            key_file = ssh_dir_tmp / "id_ed25519_ally_companion"
            key_file.write_text("dummy-private-key-placeholder\n", encoding="utf-8")

            prev_cfg = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(cfg_dir_tmp)
            try:
                srv, st = create_server(port=0, cfg=CompanionConfig(), ssh_dir=ssh_dir_tmp)
                port = st.port
                tok = st.token
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    def _req(method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                        try:
                            headers = {
                                "X-Ally-Token": tok,
                                "Origin": f"http://127.0.0.1:{port}",
                            }
                            payload = None
                            if body is not None:
                                payload = json.dumps(body).encode("utf-8")
                                headers["Content-Type"] = "application/json"
                            conn.request(method, path, body=payload, headers=headers)
                            resp = conn.getresponse()
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                        finally:
                            conn.close()

                    # 1. Pair initial handheld via POST /api/config with ssh_key, custom port, and data_root
                    st_c, c_res = _req(
                        "POST",
                        "/api/config",
                        {
                            "mode": "remote_ssh",
                            "host": "192.168.1.45",
                            "ssh_user": "Player",
                            "ssh_key": str(key_file),
                            "port": 2222,
                            "data_root": r"D:\AllyCompanion",
                        },
                    )
                    self.assertEqual(st_c, 200, c_res)
                    self.assertEqual(st.config.ssh_key, str(key_file))
                    self.assertEqual(st.config.port, 2222)
                    self.assertEqual(st.config.data_root, r"D:\AllyCompanion")

                    # 2. Post exact Household Handheld Profiles UI body (adding friendly Display Name + WoL MAC, omitting id/ssh_key/port/data_root)
                    st_up1, up1_res = _req(
                        "POST",
                        "/api/devices/upsert",
                        {
                            "name": "Living Room ROG Ally X",
                            "mode": "remote_ssh",
                            "host": "192.168.1.45",
                            "ssh_user": "Player",
                            "mac_address": "AA:BB:CC:DD:EE:FF",
                            "activate": True,
                        },
                    )
                    self.assertEqual(st_up1, 200, up1_res)
                    self.assertEqual(len(up1_res["config"]["devices"]), 1)
                    self.assertEqual(up1_res["device"]["name"], "Living Room ROG Ally X")
                    self.assertEqual(up1_res["device"]["mac_address"], "AA:BB:CC:DD:EE:FF")
                    self.assertEqual(up1_res["device"]["port"], 2222)
                    self.assertEqual(up1_res["device"]["data_root"], r"D:\AllyCompanion")
                    self.assertEqual(st.config.ssh_key, str(key_file))
                    cmd1 = st.make_transport()._base_cmd()  # type: ignore[attr-defined]
                    self.assertIn("-i", cmd1)
                    self.assertEqual(cmd1[cmd1.index("-i") + 1], str(key_file))
                    self.assertIn("-p", cmd1)
                    self.assertEqual(cmd1[cmd1.index("-p") + 1], "2222")

                    # 3. Add a second remote_ssh handheld profile without passing ssh_key -> inherits companion ssh_key
                    st_up2, up2_res = _req(
                        "POST",
                        "/api/devices/upsert",
                        {
                            "name": "Bedroom ROG Ally",
                            "mode": "remote_ssh",
                            "host": "192.168.1.46",
                            "ssh_user": "Player",
                            "activate": True,
                        },
                    )
                    self.assertEqual(st_up2, 200, up2_res)
                    self.assertEqual(len(up2_res["config"]["devices"]), 2)
                    self.assertEqual(st.config.host, "192.168.1.46")
                    self.assertEqual(st.config.ssh_key, str(key_file))
                    cmd2 = st.make_transport()._base_cmd()  # type: ignore[attr-defined]
                    self.assertIn("-i", cmd2)
                    self.assertEqual(cmd2[cmd2.index("-i") + 1], str(key_file))
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                if prev_cfg is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg

    def test_importing_settings_never_empties_the_ones_in_use(self) -> None:
        from ally_companion.pairing_wizard import export_sanitized_config, import_config_json
        from ally_companion.safety import SafetyViolationError

        used = CompanionConfig(
            host="192.168.1.45", ssh_user="Player", hidden_features=["streaming"], enabled_features=["emulation"],
            custom_emulation_root=r"D:\Emulation", mobile_enabled=True, nxm_handler_registered=True, game_info_enabled=True,
        )
        # A file that has nothing to do with this app used to blank every setting.
        for other in ({"a": 1}, {}, {"name": "x", "version": "1"}, {"host": "192.168.1.9"}, {"mode": "fast", "host": "x"}, [1]):
            with self.assertRaisesRegex(SafetyViolationError, "not a settings file"):
                import_config_json(json.dumps(other), existing_cfg=used)
        # A full export brings everything back, except what belongs to one computer or is a choice made there.
        back = import_config_json(json.dumps(export_sanitized_config(used)), existing_cfg=CompanionConfig())
        self.assertEqual(
            (back.host, back.hidden_features, back.enabled_features, back.custom_emulation_root),
            ("192.168.1.45", ["streaming"], ["emulation"], r"D:\Emulation"),
        )
        self.assertEqual((back.mobile_enabled, back.nxm_handler_registered, back.game_info_enabled), (None, False, False))
        # A short file, such as the one the website makes, changes only what it mentions.
        used.add_custom_mod_target("My Game", r"D:\Games\MyGame")
        short = import_config_json({"mode": "remote_ssh", "host": "192.168.1.9"}, existing_cfg=used)
        self.assertEqual((short.host, short.hidden_features, len(short.custom_mod_targets or [])), ("192.168.1.9", ["streaming"], 1))
        # An export made before a handheld was set up keeps the handheld in use here.
        kept = import_config_json(json.dumps(export_sanitized_config(CompanionConfig())), existing_cfg=used)
        self.assertEqual((kept.host, kept.ssh_user, kept.mobile_enabled), ("192.168.1.45", "Player", True))

    def test_round5_config_export_import_roundtrip_with_windows_backslash_ssh_keys(self) -> None:
        import http.client

        from ally_companion.pairing_wizard import export_sanitized_config, import_config_json
        from ally_companion.safety import SafetyViolationError

        for win_key in (
            r"C:\Users\Player's\.ssh\id_ed25519_ally_companion",
            r"%USERPROFILE%\.ssh\id_ed25519_ally_companion",
        ):
            src_cfg = CompanionConfig(
                mode="remote_ssh",
                host="192.168.1.45",
                ssh_user="First Last",
                ssh_key=win_key,
                port=22,
                data_root=r"D:\AllyCompanion",
            )
            exported = export_sanitized_config(src_cfg)
            imported = import_config_json(exported)
            self.assertEqual(imported.ssh_key, win_key)
            self.assertEqual(imported.host, "192.168.1.45")

        #Leading-dash option injection and shell metacharacters remain blocked
        for bad_key in ("-oProxyCommand=calc.exe", r"C:\Users\bad;cmd\.ssh\id_ed25519", "C:\\Users\\bad`id`\\key"):
            with self.assertRaises(SafetyViolationError, msg=bad_key):
                import_config_json({"mode": "remote_ssh", "host": "192.168.1.45", "ssh_key": bad_key})

        # HTTP POST /api/config/import round-trip with sanitized workbench JSON
        with tempfile.TemporaryDirectory() as tmp_cfg:
            prev_cfg = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = tmp_cfg
            try:
                srv, st = create_server(port=0, demo=True, cfg=CompanionConfig())
                t = threading.Thread(target=srv.serve_forever, daemon=True)
                t.start()
                try:
                    workbench_payload = {
                        "mode": "remote_ssh",
                        "host": "192.168.1.45",
                        "ssh_user": "Player",
                        "ssh_key": r"%USERPROFILE%\.ssh\id_ed25519_ally_companion",
                        "port": 22,
                        "data_root": r"D:\AllyCompanion",
                    }
                    conn = http.client.HTTPConnection("127.0.0.1", st.port, timeout=10)
                    try:
                        conn.request(
                            "POST",
                            "/api/config/import",
                            body=json.dumps({"raw_json": json.dumps(workbench_payload)}).encode("utf-8"),
                            headers={
                                "X-Ally-Token": st.token,
                                "Origin": f"http://127.0.0.1:{st.port}",
                                "Content-Type": "application/json",
                            },
                        )
                        resp = conn.getresponse()
                        body = json.loads(resp.read().decode("utf-8"))
                        self.assertEqual(resp.status, 200, body)
                        self.assertEqual(st.config.ssh_key, r"%USERPROFILE%\.ssh\id_ed25519_ally_companion")
                    finally:
                        conn.close()
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                if prev_cfg is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg


if __name__ == "__main__":
    unittest.main()
