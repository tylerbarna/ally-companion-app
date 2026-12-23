import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ally_companion.config import CompanionConfig
from ally_companion.web.server import create_server


class TestWebConsoleSecurity(unittest.TestCase):
    def setUp(self) -> None:
        import os

        self._tmp_cfg = tempfile.TemporaryDirectory()
        self._prev_cfg_dir = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
        os.environ["ALLY_COMPANION_CONFIG_DIR"] = self._tmp_cfg.name
        self.server, self.state = create_server(port=0, demo=True, cfg=CompanionConfig())
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.state.port}"

    def tearDown(self) -> None:
        import os

        self.server.shutdown()
        self.server.server_close()
        if self._prev_cfg_dir is None:
            os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
        else:
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = self._prev_cfg_dir
        self._tmp_cfg.cleanup()

    def test_binds_localhost_only_and_enforces_token_and_origin(self) -> None:
        self.assertEqual(self.server.server_address[0], "127.0.0.1")

        # Home HTML renders without leaking external origins or inline onclick handlers
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
        with opener.open(self.state.mint_launch_url()) as resp:
            self.assertEqual(resp.status, 200)
        with opener.open(f"{self.base_url}/") as resp:
            self.assertEqual(resp.status, 200)
            body = resp.read().decode("utf-8")
            self.assertIn("Ally Companion", body)
            self.assertIn("Restore Saved Power Settings", body)
            self.assertIn("Greenlight", body)
            self.assertIn("chiaki-ng", body)
            self.assertIn("PlayStation Remote Play", body)
            self.assertIn("setupError", body)
            self.assertNotIn("onclick=", body)

        # Missing token -> 401
        req_unauth = urllib.request.Request(f"{self.base_url}/api/overview")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req_unauth)
        self.assertEqual(ctx.exception.code, 401)

        # Cross-origin header -> 403
        req_csrf = urllib.request.Request(
            f"{self.base_url}/api/overview",
            headers={"X-Ally-Token": self.state.token, "Origin": "https://evil.example"},
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(req_csrf)
        self.assertEqual(ctx2.exception.code, 403)

        # Malformed JSON or non-object JSON -> 400 (not 500)
        for bad_payload in (b"{broken", b"[1,2,3]"):
            req_bad = urllib.request.Request(
                f"{self.base_url}/api/config",
                data=bad_payload,
                headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as ctx_bad:
                urllib.request.urlopen(req_bad)
            self.assertEqual(ctx_bad.exception.code, 400)

        # SSH option injection in /api/config -> 400
        req_inj = urllib.request.Request(
            f"{self.base_url}/api/config",
            data=json.dumps({"mode": "remote_ssh", "host": "-oProxyCommand=calc"}).encode("utf-8"),
            headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx_inj:
            urllib.request.urlopen(req_inj)
        self.assertEqual(ctx_inj.exception.code, 400)

        # Valid /api/config accepts Windows username with spaces and strips outer quotes on ssh_key
        req_cfg_ok = urllib.request.Request(
            f"{self.base_url}/api/config",
            data=json.dumps({
                "mode": "remote_ssh",
                "host": "192.168.1.45",
                "ssh_user": "First Last",
                "ssh_key": '"%USERPROFILE%\\.ssh\\id_ed25519_ally_companion"',
            }).encode("utf-8"),
            headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
            method="POST",
        )
        with tempfile.TemporaryDirectory() as cfg_tmp:
            import os
            prev_cfg_dir = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = cfg_tmp
            try:
                with urllib.request.urlopen(req_cfg_ok) as resp_cfg:
                    self.assertEqual(resp_cfg.status, 200)
                self.assertEqual(self.state.config.ssh_user, "First Last")
                self.assertEqual(self.state.config.ssh_key, r"%USERPROFILE%\.ssh\id_ed25519_ally_companion")
            finally:
                if prev_cfg_dir is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg_dir

        # Exclude and unexclude roundtrip -> 200
        for ep in ("/api/mods/exclude", "/api/mods/unexclude"):
            req_ex = urllib.request.Request(
                f"{self.base_url}{ep}",
                data=json.dumps({"name": "Stardew Valley"}).encode("utf-8"),
                headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_ex) as resp_ex:
                self.assertEqual(resp_ex.status, 200)

        # Port fallback when default port is occupied
        busy_srv, busy_state = create_server(port=self.state.port, demo=True, cfg=CompanionConfig(), allow_port_fallback=True)
        try:
            self.assertNotEqual(busy_state.port, self.state.port)
        finally:
            busy_srv.server_close()

        # Valid token & same-origin -> 200 JSON + preview endpoints
        req_ok = urllib.request.Request(
            f"{self.base_url}/api/overview",
            headers={"X-Ally-Token": self.state.token},
        )
        with urllib.request.urlopen(req_ok) as resp:
            self.assertEqual(resp.status, 200)
            data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["mode"], "demo")
            self.assertTrue(len(data["games"]) >= 2)

        req_preset = urllib.request.Request(
            f"{self.base_url}/api/presets/apply",
            data=json.dumps({"preset_id": "hibernate_on_power_button", "dry_run": True}).encode("utf-8"),
            headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req_preset) as resp:
            self.assertEqual(resp.status, 200)
            prev = json.loads(resp.read().decode("utf-8"))
            self.assertTrue(prev["dry_run"])

    def test_post_api_config_is_atomic_on_validation_error(self) -> None:
        import os

        with tempfile.TemporaryDirectory() as cfg_tmp:
            prev_cfg_dir = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = cfg_tmp
            try:
                seed_req = urllib.request.Request(
                    f"{self.base_url}/api/config",
                    data=json.dumps({
                        "mode": "remote_ssh",
                        "host": "192.168.1.45",
                        "ssh_user": "Player",
                        "ssh_key": r"C:\Users\Player\.ssh\id_ed25519_ally_companion",
                        "port": 2222,
                        "data_root": r"D:\AllyCompanion",
                    }).encode("utf-8"),
                    headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(seed_req) as resp_seed:
                    self.assertEqual(resp_seed.status, 200)

                invalid_payloads = (
                    {"host": "192.168.1.99", "data_root": r"C:\Windows"},
                    {"host": "192.168.1.99", "port": 99999},
                    {"host": "", "ssh_key": "-oProxyCommand=calc.exe"},
                    {"host": "", "data_root": r"C:\ProgramData\ssh"},
                )
                for bad_body in invalid_payloads:
                    req_bad = urllib.request.Request(
                        f"{self.base_url}/api/config",
                        data=json.dumps(bad_body).encode("utf-8"),
                        headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx_bad:
                        urllib.request.urlopen(req_bad)
                    self.assertEqual(ctx_bad.exception.code, 400)
                    self.assertEqual(self.state.config.host, "192.168.1.45")
                    self.assertEqual(self.state.config.ssh_user, "Player")
                    self.assertEqual(self.state.config.ssh_key, r"C:\Users\Player\.ssh\id_ed25519_ally_companion")
                    self.assertEqual(self.state.config.port, 2222)
                    self.assertEqual(self.state.config.data_root, r"D:\AllyCompanion")
            finally:
                if prev_cfg_dir is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg_dir


if __name__ == "__main__":
    unittest.main()
