"""End-to-end tests for Wave A-C Desktop Web endpoints, Mobile /api/v1/* routes, and CLI subcommands."""

from __future__ import annotations

import contextlib
import hashlib
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

_THIS_REPO_ROOT = Path(__file__).resolve().parents[1]
_LOCAL_SRC = _THIS_REPO_ROOT / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

import ally_companion.__main__ as cli_main
from ally_companion import sync
from ally_companion.api.server import create_mobile_server
from ally_companion.config import CompanionConfig, save_config
from ally_companion.safety import sha256_file
from ally_companion.transport.base import CommandResult
from ally_companion.web.server import create_server

try:
    from test_mobile_api import _PinnedMobileClient
except ModuleNotFoundError:
    if _THIS_REPO_ROOT not in {Path(p).resolve() for p in sys.path}:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from test_mobile_api import _PinnedMobileClient
    else:
        from tests.test_mobile_api import _PinnedMobileClient

_TINY_PNG = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)


class _WaveAbcLoopbackTransport:
    """Loopback HandheldTransport running real Python scripts in an isolated sandbox."""

    mode_name = "remote_ssh"
    target_label = "Wave A-C Sandbox Handheld"

    def __init__(self, sandbox_root: Path) -> None:
        self.root = sandbox_root
        self.user_profile = sandbox_root / "Users" / "Player"
        self.appdata = self.user_profile / "AppData" / "Roaming"
        self.localappdata = self.user_profile / "AppData" / "Local"
        self.steam_root = sandbox_root / "Steam"
        self.backup_root = sandbox_root / "AllyCompanion"
        self.screenshots_dir = self.user_profile / "Pictures" / "Screenshots"
        self.py_calls = 0
        self.ps_calls = 0
        self.unhardened_battery = False
        self.preset_is_admin = True
        self.preset_restore_requires_admin = False

        for d in (
            self.appdata,
            self.localappdata,
            self.steam_root / "steamapps" / "common" / "Stardew Valley",
            self.steam_root / "config",
            self.backup_root / "Saves",
            self.screenshots_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

        (self.steam_root / "steamapps" / "appmanifest_413150.acf").write_text(
            '"AppState"\n{\n\t"appid"\t\t"413150"\n\t"name"\t\t"Stardew Valley"\n'
            '\t"installdir"\t\t"Stardew Valley"\n\t"SizeOnDisk"\t\t"1024"\n}\n',
            encoding="utf-8",
        )
        (self.steam_root / "config" / "loginusers.vdf").write_text(
            '"users"\n{\n\t"76561198000000001"\n\t{\n\t\t"AccountName"\t\t"player_acct"\n'
            '\t\t"MostRecent"\t\t"1"\n\t\t"RememberPassword"\t\t"1"\n\t\t"WantsOfflineMode"\t\t"0"\n\t}\n}\n',
            encoding="utf-8",
        )
        self.sample_png = self.screenshots_dir / "capture_01.png"
        self.sample_png.write_bytes(_TINY_PNG)
        (self.backup_root / "Saves" / "recent_save.zip").write_bytes(b"SAVE_ARCHIVE_BYTES")

    def probe(self) -> dict[str, Any]:
        return {"ok": True, "mode": self.mode_name, "target": self.target_label, "message": "Connected"}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        _ = timeout
        self.ps_calls += 1
        if "CloseMainWindow" in script or "Stop-Process" in script:
            return CommandResult(
                0,
                json.dumps({
                    "ok": True,
                    "closed": True,
                    "already_exited": False,
                    "forced": True,
                    "graceful_attempted": True,
                    "method": "forced_after_graceful",
                    "pid": 14820,
                    "process_name": "Cyberpunk2077",
                    "exe_path": r"C:\Games\Cyberpunk 2077\bin\x64\Cyberpunk2077.exe",
                    "session_id": 1,
                }),
                "",
            )
        if "MainWindowTitle" in script and "Responding" in script:
            return CommandResult(
                0,
                json.dumps([
                    {
                        "pid": 14820,
                        "process_name": "Cyberpunk2077",
                        "session_id": 1,
                        "responding": False,
                        "window_title": "Cyberpunk 2077",
                        "exe_path": r"C:\Games\Cyberpunk 2077\bin\x64\Cyberpunk2077.exe",
                        "memory_mb": 512.0,
                    },
                    {
                        "pid": 880,
                        "process_name": "sshd",
                        "session_id": 0,
                        "responding": True,
                        "window_title": "",
                        "exe_path": r"C:\Windows\System32\OpenSSH\sshd.exe",
                        "memory_mb": 8.0,
                    },
                ]),
                "",
            )
        if "preset_backup.json" in script and "all_schemes_hibernate" in script:
            return CommandResult(
                0,
                json.dumps({
                    "is_admin": self.preset_is_admin,
                    "fast_startup_enabled": False,
                    "all_schemes_hibernate": True,
                    "bag_safe_wake_guard_enabled": True,
                    "has_backup": True,
                    "restore_requires_admin": self.preset_restore_requires_admin,
                    "scheme_count": 4,
                    "dc_power_button_index": "0x00000002",
                }),
                "",
            )
        return CommandResult(0, json.dumps({"ok": True}), "")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.py_calls += 1
        if "batteryreport" in script and "waketimers_raw" in script:
            xml_report = (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<BatteryReport xmlns="http://schemas.microsoft.com/battery/2012">'
                "<Batteries><Battery>"
                "<Id>ASUS-80WH</Id><Chemistry>LiP</Chemistry>"
                "<DesignCapacity>80000</DesignCapacity>"
                "<FullChargeCapacity>78400</FullChargeCapacity>"
                "<CycleCount>18</CycleCount>"
                "</Battery></Batteries></BatteryReport>"
            )
            return CommandResult(
                0,
                json.dumps({
                    "battery_report_xml": xml_report,
                    "win32_battery": {"estimated_charge_remaining": 85, "battery_status": 1},
                    "waketimers_raw": "There are no active wake timers in the system.",
                    "lastwake_raw": "Wake History Count - 0",
                    "requests_raw": "DISPLAY:\nNone.\nSYSTEM:\nNone.",
                    "rtcwake_qh_raw": (
                        "Current AC Power Setting Index: 0x00000002\nCurrent DC Power Setting Index: 0x00000002"
                        if self.unhardened_battery
                        else "Current AC Power Setting Index: 0x00000002\nCurrent DC Power Setting Index: 0x00000000"
                    ),
                    "hibernate_available": True,
                    "all_schemes_rtcwake_disabled": not self.unhardened_battery,
                    "waketimers_ok": True,
                    "power_button": (
                        {"all_schemes_hibernate": False, "dc_index": 1}
                        if self.unhardened_battery
                        else {"all_schemes_hibernate": True, "dc_index": 2}
                    ),
                }),
                "",
            )

        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["USERPROFILE"] = str(self.user_profile)
        env["HOME"] = str(self.user_profile)
        env["APPDATA"] = str(self.appdata)
        env["LOCALAPPDATA"] = str(self.localappdata)
        env["ALLY_STEAM_PATH"] = str(self.steam_root)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-u", "-"],
            input=script,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=timeout,
            check=False,
        )
        return CommandResult(proc.returncode, proc.stdout, proc.stderr)

    def download_file(self, remote_win_path: str, local_path: str | Path, **kwargs: Any) -> dict[str, Any]:
        _ = kwargs
        src = Path(remote_win_path)
        dst = Path(local_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}


class TestWaveAbcEndpointsAndCli(unittest.TestCase):
    def test_desktop_web_wave_abc_endpoints_zero_extra_roundtrips_and_thumbnail_headers(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "cfg"
            fake_home = root / "fake_home"
            cfg_dir.mkdir()
            fake_home.mkdir()
            tx = _WaveAbcLoopbackTransport(root / "handheld")

            prev_cfg_env = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            home_var = "USERPROFILE" if os.name == "nt" else "HOME"
            prev_home = os.environ.get(home_var)
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(cfg_dir)
            os.environ[home_var] = str(fake_home)
            try:
                cfg = CompanionConfig(mode="local_handheld", data_root=str(tx.backup_root))
                save_config(cfg)
                srv, st = create_server(port=0, demo=False, cfg=cfg, transport_override=tx)
                thr = threading.Thread(target=srv.serve_forever, daemon=True)
                thr.start()
                try:
                    def _req(
                        method: str,
                        path: str,
                        body: dict[str, Any] | None = None,
                    ) -> tuple[int, dict[str, str], bytes]:
                        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=60)
                        try:
                            headers = {"X-Ally-Token": st.token}
                            raw = json.dumps(body).encode("utf-8") if body is not None else None
                            if raw is not None:
                                headers["Content-Type"] = "application/json"
                            conn.request(method, path, body=raw, headers=headers)
                            resp = conn.getresponse()
                            hdrs = {k.lower(): v for k, v in resp.getheaders()}
                            return resp.status, hdrs, resp.read()
                        finally:
                            conn.close()

                    # 1. /api/overview embeds handheld_profile and capabilities in 1 single Python round-trip
                    tx.py_calls = 0
                    tx.ps_calls = 0
                    code_ov, _, raw_ov = _req("GET", "/api/overview")
                    self.assertEqual(code_ov, 200)
                    self.assertEqual(tx.py_calls, 1)
                    self.assertEqual(tx.ps_calls, 0)
                    ov = json.loads(raw_ov.decode("utf-8"))
                    self.assertIn("handheld_profile", ov)
                    self.assertIn("capabilities", ov)
                    self.assertEqual(len(ov["capabilities"]["ordered"]), 7)

                    # 2. /api/capabilities and /api/capabilities/setup persist config + sync state
                    code_cap, _, raw_cap = _req("GET", "/api/capabilities")
                    self.assertEqual(code_cap, 200)
                    self.assertTrue(json.loads(raw_cap.decode("utf-8"))["ok"])

                    code_cs, _, raw_cs = _req(
                        "POST",
                        "/api/capabilities/setup",
                        {"capability_id": "remote_tailscale", "action_id": "hide_capability"},
                    )
                    self.assertEqual(code_cs, 200, raw_cs)
                    cs_obj = json.loads(raw_cs.decode("utf-8"))
                    self.assertEqual(cs_obj["updated_capability"]["state"], "hidden")
                    self.assertIn("remote_tailscale", st.config.hidden_features)
                    sync_disk = sync.load_local_sync_state(cfg=st.config, config_directory=cfg_dir)
                    self.assertIn(
                        "remote_tailscale",
                        sync_disk["shared_settings"]["hidden_features"]["value"],
                    )

                    # 3. /api/battery
                    code_bat, _, raw_bat = _req("GET", "/api/battery")
                    self.assertEqual(code_bat, 200)
                    bat_obj = json.loads(raw_bat.decode("utf-8"))
                    self.assertEqual(bat_obj["health_pct"], 98.0)
                    self.assertEqual(bat_obj["bag_safety_status"], "protected")

                    # 4. /api/startup protected guard
                    code_st_blk, _, raw_st_blk = _req(
                        "POST",
                        "/api/startup/toggle",
                        {"name": "ArmouryCrateSE", "enabled": False},
                    )
                    self.assertEqual(code_st_blk, 400)
                    self.assertIn("belongs to hardware, security or the connection", json.loads(raw_st_blk.decode("utf-8"))["error"].lower())

                    # 5. /api/rescue/processes and /api/rescue/close
                    code_rp, _, raw_rp = _req("GET", "/api/rescue/processes")
                    self.assertEqual(code_rp, 200)
                    rp_obj = json.loads(raw_rp.decode("utf-8"))
                    self.assertEqual(len(rp_obj["processes"]), 1)
                    self.assertEqual(rp_obj["processes"][0]["pid"], 14820)

                    code_rc_blk, _, _ = _req(
                        "POST",
                        "/api/rescue/close",
                        {"pid": 880, "process_name": "sshd.exe", "force": True},
                    )
                    self.assertEqual(code_rc_blk, 400)

                    code_rc_ok, _, raw_rc_ok = _req(
                        "POST",
                        "/api/rescue/close",
                        {"pid": 14820, "process_name": "Cyberpunk2077.exe", "force": False},
                    )
                    self.assertEqual(code_rc_ok, 200)
                    self.assertTrue(json.loads(raw_rc_ok.decode("utf-8"))["closed"])

                    # 6. /api/media, /api/media/thumbnail (Cache-Control: private, max-age=300), and /api/media/export
                    code_med, _, raw_med = _req("GET", "/api/media?limit=10&kind=screenshot")
                    self.assertEqual(code_med, 200)
                    med_obj = json.loads(raw_med.decode("utf-8"))
                    self.assertEqual(med_obj["total_count"], 1)
                    med_id = med_obj["items"][0]["media_id"]

                    code_th, th_hdrs, th_bytes = _req("GET", f"/api/media/thumbnail?id={med_id}")
                    self.assertEqual(code_th, 200)
                    self.assertEqual(th_hdrs.get("content-type"), "image/png")
                    self.assertEqual(th_hdrs.get("cache-control"), "private, max-age=300")
                    self.assertEqual(th_bytes, _TINY_PNG)

                    code_th_404, _, _ = _req("GET", "/api/media/thumbnail?id=med_ffffffffffffffffffff")
                    self.assertEqual(code_th_404, 404)

                    code_th_400, _, _ = _req("GET", "/api/media/thumbnail?id=../../etc/passwd.png")
                    self.assertEqual(code_th_400, 400)

                    # Omitted dest_dir defaults to ~/Pictures/Ally Companion Captures
                    with mock.patch("ally_companion.web.server.Path.home", return_value=fake_home):
                        code_exp, _, raw_exp = _req("POST", "/api/media/export", {"latest_count": 5})
                    self.assertEqual(code_exp, 200, raw_exp)
                    exp_obj = json.loads(raw_exp.decode("utf-8"))
                    self.assertEqual(exp_obj["exported_count"], 1)
                    expected_default_dir = fake_home / "Pictures" / "Ally Companion Captures"
                    self.assertEqual(Path(exp_obj["dest_dir"]), expected_default_dir)
                    exported_fp = Path(exp_obj["exported"][0]["local_path"])
                    self.assertEqual(exported_fp.read_bytes(), _TINY_PNG)
                    self.assertEqual(
                        exp_obj["exported"][0]["sha256"],
                        hashlib.sha256(_TINY_PNG).hexdigest(),
                    )

                    # Steam screenshot capture omits remote_path in GET /api/media and redacts <uid> in media_id-based POST /api/media/export
                    steam_uid_num = "88776655"
                    steam_sc_dir = (
                        tx.steam_root
                        / "userdata"
                        / steam_uid_num
                        / "760"
                        / "remote"
                        / "413150"
                        / "screenshots"
                    )
                    steam_sc_dir.mkdir(parents=True, exist_ok=True)
                    (steam_sc_dir / "steam_farm_01.png").write_bytes(_TINY_PNG)

                    code_med_st, _, raw_med_st = _req("GET", "/api/media?limit=10&kind=screenshot")
                    self.assertEqual(code_med_st, 200)
                    med_st_txt = raw_med_st.decode("utf-8")
                    self.assertNotIn(steam_uid_num, med_st_txt)
                    med_st_obj = json.loads(med_st_txt)
                    steam_item = next(
                        it for it in med_st_obj["items"] if it["filename"] == "steam_farm_01.png"
                    )
                    self.assertNotIn("remote_path", steam_item)

                    steam_exp_dest = fake_home / "Pictures" / "steam_med_id_export"
                    code_exp_st, _, raw_exp_st = _req(
                        "POST",
                        "/api/media/export",
                        {
                            "remote_paths": [steam_item["media_id"]],
                            "dest_dir": str(steam_exp_dest),
                        },
                    )
                    self.assertEqual(code_exp_st, 200, raw_exp_st)
                    exp_st_txt = raw_exp_st.decode("utf-8")
                    self.assertNotIn(steam_uid_num, exp_st_txt)
                    exp_st_obj = json.loads(exp_st_txt)
                    self.assertEqual(exp_st_obj["exported_count"], 1)
                    self.assertIn("userdata", exp_st_obj["exported"][0]["remote_path"].lower())
                    self.assertIn("<uid>", exp_st_obj["exported"][0]["remote_path"])

                    # 7. /api/travel
                    code_tr, _, raw_tr = _req("GET", "/api/travel")
                    self.assertEqual(code_tr, 200)
                    tr_obj = json.loads(raw_tr.decode("utf-8"))
                    self.assertTrue(tr_obj["ok"])
                    self.assertEqual(tr_obj["score_total"], 6)
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                if prev_cfg_env is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg_env
                if prev_home is None:
                    os.environ.pop(home_var, None)
                else:
                    os.environ[home_var] = prev_home

    def test_mobile_v1_wave_abc_routes_confirmation_gate_and_cli_subcommands(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_dir = root / "cfg"
            cfg_dir.mkdir()
            tx = _WaveAbcLoopbackTransport(root / "handheld")

            prev_cfg_env = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(cfg_dir)
            try:
                cfg = CompanionConfig(mode="remote_ssh", host="192.168.10.25", data_root=str(tx.backup_root))
                cfg.upsert_device(
                    device_id="ally-main",
                    name="Primary Ally",
                    mode="remote_ssh",
                    host="192.168.10.25",
                    data_root=str(tx.backup_root),
                    activate=True,
                )
                save_config(cfg)

                mob_srv, mob_st = create_mobile_server(
                    port=0,
                    role="bridge",
                    cfg=cfg,
                    tls_dir=cfg_dir / "tls",
                    devices_path=cfg_dir / "paired_devices.json",
                    bridge_staging_dir=cfg_dir / "staging",
                    transport_override=tx,
                    handheld_transports={"ally-main": tx},
                )
                thr = threading.Thread(target=mob_srv.serve_forever, daemon=True)
                thr.start()
                try:
                    sess = mob_st.pairing_manager.start_pairing(
                        spki_sha256_b64url=mob_st.tls_identity.spki_sha256_b64url,
                        endpoints=[f"https://127.0.0.1:{mob_st.port}"],
                    )
                    client = _PinnedMobileClient(mob_st.port, mob_st.tls_identity.spki_sha256_b64url)
                    client.pair(sess.pairing_token)

                    st_cap, cap_b = client.request_json("GET", "/api/v1/h/ally-main/capabilities")
                    self.assertEqual(st_cap, 200, cap_b)
                    self.assertEqual(len(cap_b["ordered"]), 7)

                    st_cs, cs_b = client.request_json(
                        "POST",
                        "/api/v1/capabilities/setup",
                        {"capability_id": "mods", "action_id": "enable_mods_workspace"},
                    )
                    self.assertEqual(st_cs, 200, cs_b)
                    self.assertEqual(cs_b["updated_capability"]["state"], "ready")

                    st_bat, bat_b = client.request_json("GET", "/api/v1/battery")
                    self.assertEqual(st_bat, 200, bat_b)
                    self.assertEqual(bat_b["bag_safety_status"], "protected")

                    st_rp, rp_b = client.request_json("GET", "/api/v1/rescue/processes")
                    self.assertEqual(st_rp, 200, rp_b)
                    self.assertEqual(rp_b["processes"][0]["pid"], 14820)

                    # Missing X-Ally-User-Confirmed MUST return 403 CONFIRMATION_REQUIRED
                    st_unconf, unconf_b = client.request_json(
                        "POST",
                        "/api/v1/rescue/close",
                        {"pid": 14820, "process_name": "Cyberpunk2077.exe", "force": True},
                        confirmed=False,
                    )
                    self.assertEqual(st_unconf, 403, unconf_b)
                    self.assertEqual(unconf_b["error"]["code"], "CONFIRMATION_REQUIRED")

                    # With X-Ally-User-Confirmed: true succeeds
                    st_conf, conf_b = client.request_json(
                        "POST",
                        "/api/v1/rescue/close",
                        {"pid": 14820, "process_name": "Cyberpunk2077.exe", "force": False},
                        confirmed=True,
                    )
                    self.assertEqual(st_conf, 200, conf_b)
                    self.assertTrue(conf_b["closed"])

                    # Protected sshd.exe is blocked with 400 SAFETY_VIOLATION even when confirmed
                    st_prot, prot_b = client.request_json(
                        "POST",
                        "/api/v1/rescue/close",
                        {"pid": 880, "process_name": "sshd.exe", "force": True},
                        confirmed=True,
                    )
                    self.assertEqual(st_prot, 400, prot_b)
                    self.assertEqual(prot_b["error"]["code"], "SAFETY_VIOLATION")

                    st_med, med_b = client.request_json("GET", "/api/v1/media?limit=10")
                    self.assertEqual(st_med, 200, med_b)
                    self.assertEqual(med_b["total_count"], 1)
                    self.assertNotIn("remote_path", med_b["items"][0])

                    st_tr, tr_b = client.request_json("GET", "/api/v1/travel")
                    self.assertEqual(st_tr, 200, tr_b)
                    self.assertEqual(tr_b["score_total"], 6)

                    # Mixed-case capability_id / action_id normalization & confirmation guard on host-mutating actions
                    st_mix, mix_b = client.request_json(
                        "POST",
                        "/api/v1/capabilities/setup",
                        {"capability_id": "Mods", "action_id": "Enable_Mods_Workspace"},
                    )
                    self.assertEqual(st_mix, 200, mix_b)
                    self.assertEqual(mix_b["capability_id"], "mods")

                    st_mut_unconf, mut_unconf_b = client.request_json(
                        "POST",
                        "/api/v1/capabilities/setup",
                        {"capability_id": "saves", "action_id": "install_ludusavi"},
                        confirmed=False,
                    )
                    self.assertEqual(st_mut_unconf, 403, mut_unconf_b)
                    self.assertEqual(mut_unconf_b["error"]["code"], "CONFIRMATION_REQUIRED")

                    # Non-protected handheld battery state returns bag_safety_status == "attention"
                    tx.unhardened_battery = True
                    try:
                        st_att, att_b = client.request_json("GET", "/api/v1/battery")
                        self.assertEqual(st_att, 200, att_b)
                        self.assertEqual(att_b["bag_safety_status"], "attention")
                        self.assertFalse(att_b["power_button_hibernate"])
                    finally:
                        tx.unhardened_battery = False

                    # Explicit 429 RATE_LIMITED assertion on /api/v1/travel when token bucket is exhausted
                    import time as _time

                    limiter = mob_st.authenticator.client_limiter
                    with limiter._lock:
                        bucket = limiter._buckets.get(client.client_id)
                        assert bucket is not None
                        bucket.tokens = 0.0
                        bucket.last_ts = _time.monotonic() + 3600.0
                    st_rl, rl_b = client.request_json("GET", "/api/v1/travel")
                    self.assertEqual(st_rl, 429, rl_b)
                    self.assertEqual(rl_b["error"]["code"], "RATE_LIMITED")
                    with limiter._lock:
                        limiter._buckets.pop(client.client_id, None)

                    # Explicit 409 CONFLICT_LOCKED assertions for POST /api/v1/rescue/close and POST /api/v1/capabilities/setup
                    with mob_st.lock_manager.acquire("storage.move", holder="competing_client"):
                        st_lk_rescue, lk_rescue_b = client.request_json(
                            "POST",
                            "/api/v1/rescue/close",
                            {"pid": 14820, "process_name": "Cyberpunk2077.exe", "force": True},
                            confirmed=True,
                        )
                        self.assertEqual(st_lk_rescue, 409, lk_rescue_b)
                        self.assertEqual(lk_rescue_b["error"]["code"], "CONFLICT_LOCKED")

                        st_lk_cap, lk_cap_b = client.request_json(
                            "POST",
                            "/api/v1/capabilities/setup",
                            {"capability_id": "mods", "action_id": "enable_mods_workspace"},
                        )
                        self.assertEqual(st_lk_cap, 409, lk_cap_b)
                        self.assertEqual(lk_cap_b["error"]["code"], "CONFLICT_LOCKED")

                    # Non-elevated restore_windows_defaults preview: requires_admin=False when only user power plans need restore, True when hiberboot/wifi_pnp differs
                    from ally_companion.features.presets import apply_preset

                    tx.preset_is_admin = False
                    tx.preset_restore_requires_admin = False
                    prev_user_only = apply_preset(tx, "restore_windows_defaults", dry_run=True)
                    self.assertFalse(prev_user_only["requires_admin"])
                    st_pr_ok, pr_ok_b = client.request_json(
                        "POST",
                        "/api/v1/presets/apply",
                        {"preset_id": "restore_windows_defaults", "dry_run": True},
                    )
                    self.assertEqual(st_pr_ok, 200, pr_ok_b)
                    self.assertFalse(pr_ok_b["requires_admin"])
                    self.assertTrue(pr_ok_b["can_proceed"])

                    tx.preset_restore_requires_admin = True
                    prev_hb_needed = apply_preset(tx, "restore_windows_defaults", dry_run=True)
                    self.assertTrue(prev_hb_needed["requires_admin"])
                    st_pr_adm, pr_adm_b = client.request_json(
                        "POST",
                        "/api/v1/presets/apply",
                        {"preset_id": "restore_windows_defaults", "dry_run": True},
                    )
                    self.assertEqual(st_pr_adm, 200, pr_adm_b)
                    self.assertTrue(pr_adm_b["requires_admin"])
                    self.assertFalse(pr_adm_b["can_proceed"])
                    tx.preset_is_admin = True
                    tx.preset_restore_requires_admin = False

                    # Demo-mode GET /api/v1/media plural normalization & invalid kind 400 + disable_phone_companion shutdown
                    demo_srv, demo_st = create_mobile_server(
                        port=0,
                        role="handheld",
                        cfg=CompanionConfig(),
                        tls_dir=cfg_dir / "tls_demo",
                        devices_path=cfg_dir / "paired_demo.json",
                        demo=True,
                    )
                    demo_thr = threading.Thread(target=demo_srv.serve_forever, daemon=True)
                    demo_thr.start()
                    try:
                        demo_sess = demo_st.pairing_manager.start_pairing(
                            spki_sha256_b64url=demo_st.tls_identity.spki_sha256_b64url,
                            endpoints=[f"https://127.0.0.1:{demo_st.port}"],
                        )
                        demo_client = _PinnedMobileClient(
                            demo_st.port,
                            demo_st.tls_identity.spki_sha256_b64url,
                        )
                        demo_client.pair(demo_sess.pairing_token)

                        st_pl, pl_b = demo_client.request_json("GET", "/api/v1/media?kind=screenshots")
                        self.assertEqual(st_pl, 200, pl_b)
                        self.assertEqual(pl_b["kind"], "screenshot")

                        st_inv_k, inv_k_b = demo_client.request_json("GET", "/api/v1/media?kind=invalid_kind")
                        self.assertEqual(st_inv_k, 400, inv_k_b)
                        self.assertEqual(inv_k_b["error"]["code"], "SAFETY_VIOLATION")

                        # Demo-mode updated_capability uses _demo_snapshot() and rejects non-dict params with 400 SAFETY_VIOLATION
                        st_demo_show, demo_show_b = demo_client.request_json(
                            "POST",
                            "/api/v1/capabilities/setup",
                            {"capability_id": "saves", "action_id": "show_capability"},
                        )
                        self.assertEqual(st_demo_show, 200, demo_show_b)
                        self.assertEqual(demo_show_b["updated_capability"]["state"], "ready")

                        st_bad_params, bad_params_b = demo_client.request_json(
                            "POST",
                            "/api/v1/capabilities/setup",
                            {
                                "capability_id": "mods",
                                "action_id": "enable_mods_workspace",
                                "params": "invalid_non_dict",
                            },
                        )
                        self.assertEqual(st_bad_params, 400, bad_params_b)
                        self.assertEqual(bad_params_b["error"]["code"], "SAFETY_VIOLATION")

                        st_dis_ph, dis_ph_b = demo_client.request_json(
                            "POST",
                            "/api/v1/capabilities/setup",
                            {"capability_id": "Phone_Companion", "action_id": "Disable_Phone_Companion"},
                            confirmed=True,
                        )
                        self.assertEqual(st_dis_ph, 200, dis_ph_b)
                        self.assertTrue(demo_st.shutdown_event.is_set())
                    finally:
                        demo_srv.shutdown()
                        demo_srv.server_close()
                finally:
                    mob_srv.shutdown()
                    mob_srv.server_close()

                # Exercise new CLI subcommands via ally_companion.__main__.main
                exp_dir = root / "Pictures" / "cli_exports"
                with (
                    mock.patch("ally_companion.__main__._build_transport", return_value=tx),
                    mock.patch.object(Path, "home", return_value=root),
                ):
                    for argv in (
                        ["battery"],
                        ["rescue", "list"],
                        ["rescue", "close", "14820", "Cyberpunk2077.exe"],
                        ["media", "list", "--limit", "5", "--kind", "screenshot"],
                        ["media", "export", "--dest", str(exp_dir), "--latest", "5"],
                        ["travel-check"],
                        ["feature-setup", "status"],
                        ["feature-setup", "mods", "enable_mods_workspace"],
                    ):
                        buf = io.StringIO()
                        with contextlib.redirect_stdout(buf):
                            rc = cli_main.main(argv)
                        self.assertEqual(rc, 0, f"CLI {argv} failed: {buf.getvalue()}")
                        parsed = json.loads(buf.getvalue())
                        self.assertTrue(parsed.get("ok", True))

                    # Startup CLI protected check exits 1 cleanly with JSON error on stderr
                    err_buf = io.StringIO()
                    with contextlib.redirect_stderr(err_buf):
                        rc_blk = cli_main.main(["startup", "disable", "ArmouryCrateSE"])
                    self.assertEqual(rc_blk, 1)
                    self.assertFalse(json.loads(err_buf.getvalue())["ok"])

                # End-to-end CLI dispatch for pair-mobile (--demo, --host/--role bridge --serve) and devices list
                pm_buf = io.StringIO()
                with contextlib.redirect_stdout(pm_buf):
                    rc_pm = cli_main.main(["pair-mobile", "--demo", "--json"])
                self.assertEqual(rc_pm, 0, pm_buf.getvalue())
                pm_parsed = json.loads(pm_buf.getvalue())
                self.assertTrue(pm_parsed["uri"].startswith("allypair://v1?"))
                self.assertEqual(pm_parsed["role"], "handheld")

                captured_states: list[Any] = []

                def _capture_serve_loop(srv_obj: Any, st_obj: Any, **_kw: Any) -> int:
                    captured_states.append(st_obj)
                    srv_obj.server_close()
                    return 0

                pm_srv_buf = io.StringIO()
                with (
                    mock.patch("ally_companion.agent._serve_loop", side_effect=_capture_serve_loop),
                    contextlib.redirect_stdout(pm_srv_buf),
                ):
                    rc_pm_srv = cli_main.main(
                        [
                            "--host",
                            "192.168.1.222",
                            "pair-mobile",
                            "--role",
                            "bridge",
                            "--bind",
                            "127.0.0.1",
                            "--port",
                            "0",
                            "--serve",
                            "--demo",
                            "--json",
                        ]
                    )
                self.assertEqual(rc_pm_srv, 0, pm_srv_buf.getvalue())
                self.assertEqual(len(captured_states), 1)
                self.assertEqual(captured_states[0].config.host, "192.168.1.222")
                self.assertEqual(captured_states[0].config.mode, "remote_ssh")
                self.assertNotEqual(captured_states[0].port, 8767)

                dev_buf = io.StringIO()
                with contextlib.redirect_stdout(dev_buf):
                    rc_dev = cli_main.main(["devices", "list", "--json"])
                self.assertEqual(rc_dev, 0, dev_buf.getvalue())
                self.assertIn("devices", json.loads(dev_buf.getvalue()))
            finally:
                if prev_cfg_env is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg_env


if __name__ == "__main__":
    unittest.main()
