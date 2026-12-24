"""Regression tests for the audit of the local console, phone API, TLS, pairing, and power paths."""

import base64
import contextlib
import datetime as dt
import http.client
import io
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from ally_companion.__main__ import main as app_main
from ally_companion.api import handlers
from ally_companion.api import tls as tls_mod
from ally_companion.api.auth import (
    AuthError,
    PairingManager,
    RequestAuthenticator,
    sign_canonical_ed25519,
)
from ally_companion.api.pairing import PairingError
from ally_companion.api.server import MAX_EVENT_STREAMS_PER_CLIENT, create_mobile_server
from ally_companion.api.tls import ensure_tls_identity
from ally_companion.config import CompanionConfig, load_config, save_config
from ally_companion.features import save_picker
from ally_companion.jobs import JobManager
from ally_companion.locks import OperationLockManager
from ally_companion.pairing_wizard import (
    CustomSshdConfigError,
    PendingPinPairing,
    TemporaryPinPairingServer,
    build_handheld_bootstrap_bundle,
    complete_pin_pairing,
    compute_pair_code,
    compute_pair_commitment,
    ensure_companion_ssh_key,
)
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from ally_companion.web import server as web_server
from ally_companion.web.server import (
    content_disposition,
    create_server,
    run_power_action,
    update_shared_config,
)
from ally_companion.web.ui import render_console_html
from tests.test_mobile_api import _PinnedMobileClient

SPKI = "F" * 43


def _public_b64(key: Ed25519PrivateKey) -> str:
    return base64.b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode("ascii")


@contextlib.contextmanager
def _serving(server: Any):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=30)


def _console_post(state: Any, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", state.port, timeout=60)
    try:
        conn.request(
            "POST",
            path,
            body=json.dumps(body).encode("utf-8"),
            headers={
                "X-Ally-Token": state.token,
                "Origin": f"http://127.0.0.1:{state.port}",
                "Content-Type": "application/json",
            },
        )
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


def _wait_for_job(jobs: JobManager, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        out = next(j for j in jobs.list_recent(20) if j.job_id == job_id).to_dict()
        if out["status"] in ("completed", "failed", "cancelled"):
            return out
        time.sleep(0.02)
    raise AssertionError("the job did not finish")


class _IsolatedTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.root / "cfg")})
        env.start()
        self.addCleanup(env.stop)


class TestConfirmationKey(_IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.pairing = PairingManager(devices_path=self.root / "devices.json")
        self.auth = RequestAuthenticator(self.pairing)
        self.device_key = Ed25519PrivateKey.generate()
        self.confirm_key = Ed25519PrivateKey.generate()

    def _pair(self, *, confirm: str) -> str:
        sess = self.pairing.start_pairing(spki_sha256_b64url=SPKI, endpoints=["https://127.0.0.1:8766"])
        return self.pairing.complete_pairing(
            pairing_token=sess.pairing_token,
            client_name="Phone",
            platform="ios",
            ed25519_pubkey_b64=_public_b64(self.device_key),
            confirm_pubkey_b64=confirm,
        )["client_id"]

    def _verify(
        self,
        client_id: str,
        *,
        signed_confirmed: bool,
        header: bool,
        confirm_key: Ed25519PrivateKey | None,
        confirm_body: bytes = b"{}",
    ) -> Any:
        ts_ms, nonce = int(time.time() * 1000), secrets.token_hex(16)

        def _sign(key: Ed25519PrivateKey, signed_body: bytes) -> str:
            return sign_canonical_ed25519(
                key,
                method="POST",
                raw_path_and_query="/api/v1/power/action",
                timestamp_ms=ts_ms,
                nonce=nonce,
                body=signed_body,
                user_confirmed=signed_confirmed,
            )

        headers = {
            "X-Ally-Client-Id": client_id,
            "X-Ally-Timestamp": str(ts_ms),
            "X-Ally-Nonce": nonce,
            "X-Ally-Signature": _sign(self.device_key, b"{}"),
        }
        if header:
            headers["X-Ally-User-Confirmed"] = "true"
        if confirm_key is not None:
            headers["X-Ally-Confirm-Signature"] = _sign(confirm_key, confirm_body)
        return self.auth.verify_request(
            method="POST",
            raw_path_and_query="/api/v1/power/action",
            headers=headers,
            body=b"{}",
            high_risk=True,
        )

    def _assert_code(self, code: str, client_id: str, **kwargs: Any) -> None:
        with self.assertRaises(AuthError) as ctx:
            self._verify(client_id, **kwargs)
        self.assertEqual(ctx.exception.code, code)

    def test_confirmed_header_cannot_be_added_or_removed(self) -> None:
        cid = self._pair(confirm=_public_b64(self.confirm_key))
        for signed, header in ((False, True), (True, False)):
            self._assert_code(
                "AUTH_INVALID_SIGNATURE",
                cid,
                signed_confirmed=signed,
                header=header,
                confirm_key=self.confirm_key,
            )

    def test_high_risk_needs_the_separate_confirm_key(self) -> None:
        cid = self._pair(confirm=_public_b64(self.confirm_key))
        # The everyday device key cannot stand in for the biometric one, nor can an approval of another body.
        for key, body in ((None, b"{}"), (self.device_key, b"{}"), (self.confirm_key, b'{"other": 1}')):
            self._assert_code(
                "CONFIRMATION_REQUIRED",
                cid,
                signed_confirmed=True,
                header=True,
                confirm_key=key,
                confirm_body=body,
            )
        self._verify(cid, signed_confirmed=True, header=True, confirm_key=self.confirm_key)

    def test_phone_without_confirm_key_must_pair_again(self) -> None:
        cid = self._pair(confirm="")
        self._assert_code(
            "CONFIRMATION_KEY_REQUIRED", cid, signed_confirmed=True, header=True, confirm_key=self.confirm_key
        )

    def test_confirm_key_must_differ_from_device_key(self) -> None:
        with self.assertRaises(PairingError):
            self._pair(confirm=_public_b64(self.device_key))


class TestQrPairingLockout(_IsolatedTestCase):
    def test_wrong_tokens_from_one_address_do_not_lock_out_the_owner(self) -> None:
        pairing = PairingManager(devices_path=self.root / "devices.json")
        sess = pairing.start_pairing(spki_sha256_b64url=SPKI, endpoints=["https://127.0.0.1:8766"])

        def _complete(token: str, source: str) -> dict[str, Any]:
            return pairing.complete_pairing(
                pairing_token=token,
                client_name="Phone",
                platform="ios",
                ed25519_pubkey_b64=_public_b64(Ed25519PrivateKey.generate()),
                client_source=source,
            )

        for _ in range(6):
            with self.assertRaises(PairingError):
                _complete("Z" * 43, "192.168.1.66")
        with self.assertRaises(PairingError):
            _complete(sess.pairing_token, "192.168.1.66")
        self.assertTrue(_complete(sess.pairing_token, "192.168.1.20")["client_id"])


class TestTlsListener(_IsolatedTestCase):
    def test_renewal_keeps_the_pinned_key(self) -> None:
        tls_dir = self.root / "tls"
        first = ensure_tls_identity(tls_dir=tls_dir, validity_days=5)
        renewed = ensure_tls_identity(tls_dir=tls_dir)
        self.assertEqual(renewed.spki_sha256_b64url, first.spki_sha256_b64url)
        cert = x509.load_pem_x509_certificate(renewed.cert_path.read_bytes())
        self.assertGreater(
            tls_mod._cert_bounds_utc(cert)[1], dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=100)
        )
        renewed.cert_path.unlink()
        self.assertEqual(ensure_tls_identity(tls_dir=tls_dir).spki_sha256_b64url, first.spki_sha256_b64url)

    def test_silent_client_does_not_block_others(self) -> None:
        server, state = create_mobile_server(bind_host="127.0.0.1", port=0, demo=True, cfg=CompanionConfig())
        with _serving(server):
            stalled = socket.create_connection(("127.0.0.1", state.port), timeout=5)
            self.addCleanup(stalled.close)
            time.sleep(0.2)
            conn = http.client.HTTPSConnection(
                "127.0.0.1", state.port, timeout=3, context=ssl._create_unverified_context()
            )
            self.addCleanup(conn.close)
            conn.request("GET", "/api/v1/ping")
            self.assertEqual(conn.getresponse().status, 200)


class _CountingTransport:
    mode_name = "remote_ssh"
    target_label = "Handheld"

    def __init__(self) -> None:
        self.probes = 0

    def probe(self) -> dict[str, Any]:
        self.probes += 1
        return {"ok": False, "error": "offline"}


class TestPhoneApi(_IsolatedTestCase):
    @contextlib.contextmanager
    def _phone(self, **kwargs: Any):
        cfg = kwargs.pop("cfg", None) or CompanionConfig()
        server, state = create_mobile_server(
            bind_host="127.0.0.1",
            port=0,
            demo=True,
            cfg=cfg,
            tls_dir=self.root / "tls",
            devices_path=self.root / "devices.json",
            **kwargs,
        )
        with _serving(server):
            yield self._pair(state), state

    def _pair(self, state: Any) -> _PinnedMobileClient:
        spki = state.tls_identity.spki_sha256_b64url
        sess = state.pairing_manager.start_pairing(
            spki_sha256_b64url=spki, endpoints=[f"https://127.0.0.1:{state.port}"]
        )
        client = _PinnedMobileClient(state.port, spki)
        client.pair(sess.pairing_token)
        return client

    def test_mutations_require_confirmation(self) -> None:
        upload = {"root": "inbox", "rel_path": "a.zip", "total_bytes": 1, "sha256": "0" * 64}
        gated: list[tuple[str, dict[str, Any]]] = [
            ("/api/v1/transfers/uploads", upload),
            ("/api/v1/mods/games/413150/toggle", {"mod_name": "SampleMod", "action": "disable"}),
            ("/api/v1/capabilities/setup", {"capability_id": "saves", "action_id": "install_ludusavi"}),
            ("/api/v1/capabilities/setup", {"capability_id": "made_up", "action_id": "future_action"}),
            ("/api/v1/power/action", {"action": "sleep", "dry_run": False, "confirm_disconnect": True}),
            ("/api/v1/storage/resume-sd-restore", {"drive_letter": "D", "dry_run": False}),
            ("/api/v1/agent/shutdown", {}),
        ]
        with self._phone() as (client, _state):
            for path, body in gated:
                status, out = client.request_json("POST", path, body)
                self.assertEqual((status, out.get("error", {}).get("code")), (403, "CONFIRMATION_REQUIRED"), path)

    def test_phone_cannot_manage_other_phones_or_tls_or_see_ssh_details(self) -> None:
        cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.88", ssh_user="Player")
        cfg.upsert_device(device_id="one", name="One", host="192.168.1.88", ssh_user="Player", ssh_key="~/.ssh/id_test")
        with self._phone(role="bridge", cfg=cfg) as (client, state):
            other = self._pair(state)
            before = state.tls_identity.spki_sha256_b64url
            status, _ = client.request_json("DELETE", f"/api/v1/devices/{other.client_id}", confirmed=True)
            self.assertEqual(status, 403)
            self.assertEqual(other.request_json("GET", "/api/v1/handhelds")[0], 200)
            self.assertEqual(client.request_json("POST", "/api/v1/tls/rotate", {}, confirmed=True)[0], 403)
            self.assertEqual(ensure_tls_identity(tls_dir=self.root / "tls").spki_sha256_b64url, before)

            text = json.dumps(client.request_json("GET", "/api/v1/handhelds")[1])
            self.assertNotIn("id_test", text)
            self.assertNotIn("ssh_key", text)
            self.assertEqual(client.request_json("DELETE", f"/api/v1/devices/{client.client_id}")[0], 200)

    def test_partial_save_backup_reaches_the_phone_with_its_skipped_list(self) -> None:
        partial = {
            "ok": False,
            "partial": True,
            "snapshot_id": "s1",
            "error": "This backup is incomplete.",
            "skipped_files": [{"path": "C:\\save.dat", "reason": "in use"}],
            "games_summary": {"games": [{"name": "Hades"}]},
        }
        nothing = {"ok": False, "nothing_to_back_up": True, "error": "No save files were found."}
        server, state = create_mobile_server(
            bind_host="127.0.0.1",
            port=0,
            cfg=CompanionConfig(mode="remote_ssh", host="192.168.1.88", ssh_user="Player"),
            tls_dir=self.root / "tls",
            devices_path=self.root / "devices.json",
            transport_override=_PowerTransport(goes_offline=False),  # type: ignore[arg-type]
        )
        with _serving(server):
            client = self._pair(state)
            for result, status, text in ((partial, "completed", "incomplete"), (nothing, "failed", "No save files")):
                listed = {"ok": True, "engine": "ludusavi", "games_summary": result.get("games_summary", {})}
                state._save_lists.clear()
                with (
                    mock.patch.object(handlers, "run_save_backup", return_value=listed),
                    mock.patch.object(save_picker, "run_save_backup", return_value=result),
                ):
                    code, out = client.request_json("POST", "/api/v1/saves/backup", {"dry_run": False})
                    self.assertEqual(code, 202, out)
                    job = _wait_for_job(state.job_manager, out.get("job_id") or out["job"]["job_id"])
                self.assertEqual(job["status"], status, job)
                self.assertIn(text, f"{job['message']} {job['error']}")
                if status == "completed":
                    self.assertIs(job["result"]["ok"], False)
                    self.assertEqual(job["result"]["skipped_files"], partial["skipped_files"])

    def test_wrong_pairing_tokens_are_counted_per_address(self) -> None:
        with self._phone() as (_client, state):
            spki = state.tls_identity.spki_sha256_b64url
            state.pairing_manager.start_pairing(spki_sha256_b64url=spki, endpoints=["https://127.0.0.1:1"])
            with self.assertRaises(AssertionError):
                _PinnedMobileClient(state.port, spki).pair("Z" * 43)
            self.assertEqual(list(state.pairing_manager._source_failures), ["127.0.0.1"])

    def test_event_streams_are_capped_per_phone(self) -> None:
        server, state = create_mobile_server(bind_host="127.0.0.1", port=0, demo=True, cfg=CompanionConfig())
        self.addCleanup(server.server_close)
        with contextlib.ExitStack() as held:
            for _ in range(MAX_EVENT_STREAMS_PER_CLIENT):
                held.enter_context(state.event_stream_slot("phone"))
            with self.assertRaises(handlers.ApiError) as ctx, state.event_stream_slot("phone"):
                self.fail("the extra stream was admitted")
            self.assertEqual(ctx.exception.code, "RATE_LIMITED")
            with state.event_stream_slot("another-phone"):
                pass
        with state.event_stream_slot("phone"):
            pass

    def test_unknown_handheld_ids_are_not_probed_or_remembered(self) -> None:
        tx = _CountingTransport()
        server, state = create_mobile_server(
            role="bridge",
            bind_host="127.0.0.1",
            port=0,
            cfg=CompanionConfig(mode="remote_ssh", host="192.168.1.88", ssh_user="Player"),
            handheld_transports={"known": tx},  # type: ignore[dict-item]
            transport_override=tx,  # type: ignore[arg-type]
        )
        self.addCleanup(server.server_close)
        for i in range(20):
            self.assertFalse(state.probe_handheld_reachable(f"made-up-{i}"))
        self.assertEqual(tx.probes, 0)
        self.assertEqual(state._probe_cache, {})
        state.probe_handheld_reachable("known")
        self.assertEqual(tx.probes, 1)

    def test_catalog_redirect_host_is_checked_before_connecting(self) -> None:
        handler = handlers._CatalogRedirectHandler()
        req = urllib.request.Request("https://github.com/a/b/releases/download/v1/mod.zip")

        def _follow(target: str) -> Any:
            return handler.redirect_request(req, io.BytesIO(), 302, "Found", {}, target)

        for target in ("https://evil.example/mod.zip", "http://github.com/mod.zip", "https://127.0.0.1/mod.zip"):
            with self.assertRaises(handlers.ApiError):
                _follow(target)
        self.assertIsNotNone(_follow("https://objects.githubusercontent.com/mod.zip"))


class TestConsoleLaunchAndPage(_IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()
        server, self.state = create_server(port=0, demo=True, cfg=CompanionConfig())
        running = _serving(server)
        running.__enter__()
        self.addCleanup(running.__exit__, None, None, None)

    def _get(self, path: str, cookie: str = "") -> tuple[int, dict[str, str], str]:
        conn = http.client.HTTPConnection("127.0.0.1", self.state.port, timeout=60)
        try:
            conn.request("GET", path, headers={"Cookie": cookie} if cookie else {})
            resp = conn.getresponse()
            return resp.status, dict(resp.getheaders()), resp.read().decode("utf-8")
        finally:
            conn.close()

    def test_page_and_token_need_the_one_time_launch_link(self) -> None:
        status, _, page = self._get("/")
        self.assertEqual(status, 403)
        self.assertNotIn(self.state.token, page)

        path = self.state.mint_launch_url().split(str(self.state.port), 1)[1]
        status, headers, page = self._get(path)
        self.assertEqual(status, 200)
        self.assertNotIn(self.state.token, page)
        cookie = headers["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Strict", cookie)
        self.assertEqual(self._get(path)[0], 403)

        for _reload in range(2):
            status, _, page = self._get("/", cookie.split(";", 1)[0])
            self.assertEqual(status, 200)
            self.assertIn(self.state.token, page)

    def test_scripts_need_a_fresh_nonce(self) -> None:
        cookie = f"{self.state.session_cookie_name}={self.state._session_cookie}"
        nonces = []
        for _ in range(2):
            _, headers, page = self._get("/", cookie)
            directives = headers["Content-Security-Policy"].split(";")
            script_src = next(d for d in directives if d.strip().startswith("script-src"))
            self.assertNotIn("unsafe-inline", script_src)
            nonce = script_src.split("'nonce-", 1)[1].split("'", 1)[0]
            self.assertIn(f'<script nonce="{nonce}"', page)
            self.assertNotRegex(page, r"<[a-z][^>]*\son(?:click|error|load|change|input)=")
            nonces.append(nonce)
        self.assertNotEqual(*nonces)

    def test_non_latin_download_names(self) -> None:
        header = content_disposition('進撃 "x".png')
        header.encode("latin-1")
        self.assertIn("filename*=UTF-8''", header)
        self.assertNotIn("\n", content_disposition("a\r\nSet-Cookie: x=1.png"))

    @unittest.skipUnless(shutil.which("node"), "needs Node.js")
    def test_ui_lists_what_an_operation_left_out(self) -> None:
        page = render_console_html("t", csp_nonce="n")
        source = re.search(r"const RESULT_LISTS = .*?(?=function showResult)", page, re.DOTALL)
        assert source is not None
        result = {
            "warnings": ["Backup is incomplete: a.dat."],
            "skipped_files": [{"path": "a.dat", "reason": "in use"}, {"path": "b.dat", "reason": "denied"}],
            "missing_mods": ["OldMod"],
            "unsupported_items": [{"name": "x.zip", "kind": "damaged_zip"}],
            "failed_count": 2,
            "source_cleanup_incomplete": True,
        }
        script = f"{source.group(0)}\nconsole.log(resultNotes({json.dumps(result)})); console.log(resultNotes({{ok: true}}) === '');"
        out = subprocess.run(["node", "-"], input=script, capture_output=True, encoding="utf-8", timeout=90, check=True).stdout
        for text in ("b.dat (denied)", "OldMod", "x.zip (damaged zip)", "2 folders could not be removed", "original files"):
            self.assertIn(text, out)
        self.assertEqual(out.count("a.dat"), 1)
        self.assertIn("true", out)

    def test_captures_can_only_be_exported_to_media_folders(self) -> None:
        for dest in (str(self.root / "anywhere"), str(Path.home() / ".ssh"), str(Path.home() / "Pictures" / ".." / "x")):
            status, out = _console_post(self.state, "/api/media/export", {"dest_dir": dest})
            self.assertEqual(status, 400, (dest, out))
        self.assertEqual(_console_post(self.state, "/api/media/export", {})[0], 200)

    def test_only_the_console_can_replace_the_phone_certificate(self) -> None:
        with mock.patch.object(self.state, "mobile_bind_host", "127.0.0.1"):
            _, before, _ = self.state.get_mobile_pairing_context()
            status, out = _console_post(self.state, "/api/mobile/rotate-tls", {})
        self.assertEqual(status, 200, out)
        self.assertNotEqual(out["spki_sha256"], before.spki_sha256_b64url)


class _HangingTransport:
    """Stands in for a handheld that accepts connections and then hangs."""

    mode_name = "remote_ssh"
    target_label = "Handheld"

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.release = threading.Event()

    def probe(self) -> dict[str, Any]:
        self.entered.set()
        self.release.wait(10)
        return {"ok": False, "error": "offline"}

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        self.probe()
        return CommandResult(1, "", "offline")

    run_powershell = run_python


class _Asleep(_HangingTransport):
    def probe(self) -> dict[str, Any]:
        return {"ok": False, "error": "offline"}


class TestSettingsLocks(_IsolatedTestCase):
    def test_no_settings_lock_is_held_while_the_handheld_hangs(self) -> None:
        tx = _HangingTransport()
        cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.88", ssh_user="Player")
        server, state = create_server(port=0, cfg=cfg, transport_override=tx)  # type: ignore[arg-type]
        with _serving(server):
            worker = threading.Thread(target=_console_post, args=(state, "/api/sync/run", {}), daemon=True)
            worker.start()
            try:
                self.assertTrue(tx.entered.wait(5), "sync never reached the handheld")
                for lock in (state._config_lock, state._cache_lock):
                    self.assertTrue(lock.acquire(timeout=1), "a lock is held during handheld I/O")
                    lock.release()
            finally:
                tx.release.set()
                worker.join(timeout=30)

    def test_a_setting_changed_and_changed_back_is_not_lost(self) -> None:
        save_config(CompanionConfig(mobile_enabled=True))
        live = load_config()
        lock = threading.RLock()
        for value in (False, True, False, True):

            def _work(cfg: CompanionConfig, new: bool = value) -> None:
                cfg.mobile_enabled = new
                save_config(cfg)

            update_shared_config(lock, lambda: live, _work)
            self.assertIs(live.mobile_enabled, value)
            self.assertIs(load_config().mobile_enabled, value)

    def test_list_edits_keep_what_another_process_added(self) -> None:
        save_config(CompanionConfig(excluded_games=["One"]))
        server, state = create_server(port=0, cfg=load_config())  # not Preview Mode: that one saves nothing
        other = load_config()
        other.excluded_games = ["One", "FromOtherProcess"]
        save_config(other)
        with _serving(server):
            self.assertEqual(_console_post(state, "/api/mods/exclude", {"name": "Two"})[0], 200)
        self.assertEqual(sorted(load_config().excluded_games or []), ["FromOtherProcess", "One", "Two"])

    def test_the_history_does_not_claim_what_another_program_changed_meanwhile(self) -> None:
        """Saving takes over the other program's change. It must not be listed, or dated, as part of this setup."""
        def work(_tx: Any, cfg: CompanionConfig, **_kwargs: Any) -> dict[str, Any]:
            other = load_config()
            other.pc_streaming_host = "from-the-other-program"
            save_config(other)
            cfg.hidden_features = ["emulation"]
            return {"ok": True, "message": "Emulation is hidden."}

        ask = {"capability_id": "emulation", "action_id": "hide_capability", "params": {}}
        for way in ("page", "command line"):
            module = "ally_companion.web.server" if way == "page" else "ally_companion.__main__"
            save_config(CompanionConfig(mode="remote_ssh", host="192.0.2.7", pc_streaming_host="before"))
            with (
                self.subTest(way=way),
                mock.patch(f"{module}.run_capability_setup_action", side_effect=work),
                mock.patch(f"{module}.record_local_mutation") as record,
            ):
                if way == "page":
                    server, state = create_server(port=0, cfg=load_config())
                    with _serving(server), mock.patch.object(state, "make_transport", return_value=_Asleep()):
                        self.assertEqual(_console_post(state, "/api/capabilities/setup", ask)[0], 200)
                else:
                    with mock.patch("ally_companion.__main__.SshTransport", return_value=_Asleep()), contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(app_main(["feature-setup", "emulation", "hide_capability"]), 0)
                self.assertEqual(record.call_args.kwargs["shared_settings_changes"], {"hidden_features": ["emulation"]})
                self.assertEqual(load_config().pc_streaming_host, "from-the-other-program")

    def test_settings_changed_meanwhile_win(self) -> None:
        live = CompanionConfig(pc_streaming_host="old", custom_emulation_root="")

        def _work(cfg: CompanionConfig) -> None:
            live.pc_streaming_host = "typed-by-user"
            cfg.pc_streaming_host = "from-sync"
            cfg.custom_emulation_root = "D:\\Emulation"

        update_shared_config(threading.RLock(), lambda: live, _work)
        self.assertEqual(live.pc_streaming_host, "typed-by-user")
        self.assertEqual(live.custom_emulation_root, "D:\\Emulation")


class _PowerTransport:
    mode_name = "remote_ssh"
    target_label = "Handheld"

    def __init__(self, *, returncode: int = 0, goes_offline: bool = True) -> None:
        self.returncode = returncode
        self.goes_offline = goes_offline
        self.sent: list[str] = []

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        self.sent.append(script)
        return CommandResult(self.returncode, "", "refused" if self.returncode else "")

    def probe(self) -> dict[str, Any]:
        return {"ok": not (self.sent and self.goes_offline)}


class TestPowerActions(_IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.locks = OperationLockManager()
        self.jobs = JobManager(lock_manager=self.locks)
        self.idle = self._start(mock.patch("ally_companion.device_lock.assert_device_idle", return_value=None))
        self.hibernate = self._start(
            mock.patch("ally_companion.features.battery.query_hibernate_available", return_value=True)
        )
        self._start(mock.patch.object(web_server, "POWER_OFFLINE_WAIT_SECONDS", 0.3))
        self._start(mock.patch.object(web_server, "POWER_POLL_INTERVAL_SECONDS", 0.02))
        self._start(mock.patch.object(web_server, "POWER_FAILURE_SETTLE_SECONDS", 0.05))

    def _start(self, patcher: Any) -> Any:
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _run(self, tx: _PowerTransport, action: str = "hibernate") -> Any:
        job = self.jobs.submit(
            f"power.{action}",
            lambda rep: run_power_action(rep, tx, action, delay_seconds=0.05),  # type: ignore[arg-type]
        )
        self.assertIsNotNone(self.locks.current_lock(), "nothing may start between the request and the command")
        return _wait_for_job(self.jobs, job.job_id)

    def test_success_requires_the_handheld_to_go_offline(self) -> None:
        out = self._run(_PowerTransport())
        self.assertEqual(out["result"]["outcome"], "offline", out)

    def test_still_answering_is_a_failure(self) -> None:
        for code in (0, 1):
            out = self._run(_PowerTransport(goes_offline=False, returncode=code))
            self.assertEqual(out["status"], "failed", out)
            self.assertIn(web_server.STILL_AWAKE_MESSAGE, json.dumps(out, ensure_ascii=False))

    def test_hibernate_is_refused_unless_known_to_work(self) -> None:
        for answer in (False, None):
            self.hibernate.return_value = answer
            tx = _PowerTransport()
            self.assertEqual(self._run(tx)["status"], "failed")
            self.assertEqual(tx.sent, [])

    def test_refused_while_another_computer_is_working(self) -> None:
        self.idle.side_effect = SafetyViolationError("busy")
        tx = _PowerTransport()
        self.assertEqual(self._run(tx, "restart")["status"], "failed")
        self.assertEqual(tx.sent, [])


class TestPinPairing(_IsolatedTestCase):
    PIN = "482915"

    def _listener(self, installed: list[str], **kwargs: Any) -> TemporaryPinPairingServer:
        def _apply(pub: str, _subnet: str, _tailscale: bool) -> dict[str, Any]:
            installed.append(pub)
            return {"ok": True, "ssh_user": "Player", "hostname": "ALLY"}

        srv = TemporaryPinPairingServer(
            bind_host="127.0.0.1", port=0, ttl_seconds=60, pin=self.PIN, apply_key_callback=_apply, **kwargs
        )
        srv.start_background()
        self.addCleanup(srv.stop)
        return srv

    def _desktop(self, port: int, name: str) -> PendingPinPairing:
        return PendingPinPairing(handheld_host="127.0.0.1", pin=self.PIN, pair_port=port, ssh_dir=self.root / name)

    def _approval(self, srv: TemporaryPinPairingServer) -> tuple[str, str, str]:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            pending = srv.pending_approval()
            if pending is not None:
                return pending
            time.sleep(0.02)
        self.fail("the handheld never asked for approval")

    def test_relaying_attacker_who_knows_the_pin_shows_different_codes(self) -> None:
        installed: list[str] = []
        handheld = self._listener(installed)
        fake_handheld = self._listener([])
        victim = self._desktop(fake_handheld.port, "victim")
        attacker = self._desktop(handheld.port, "attacker")
        session_id, shown_on_handheld, _ip = self._approval(handheld)
        self.assertEqual(shown_on_handheld, attacker.code)
        self.assertNotEqual(shown_on_handheld, victim.code)
        self.assertEqual(installed, [])
        handheld.respond(session_id, False)
        with self.assertRaises(SafetyViolationError):
            attacker.poll()
        self.assertEqual(installed, [])

    def test_code_covers_the_certificate_and_the_key(self) -> None:
        nonces = (b"a" * 32, b"b" * 32)
        base = compute_pair_code(b"c" * 32, "ssh-ed25519 AAAA", "", True, *nonces)
        self.assertGreaterEqual(sum(ch.isalnum() for ch in base) * 5, 40)
        self.assertNotEqual(base, compute_pair_code(b"d" * 32, "ssh-ed25519 AAAA", "", True, *nonces))
        self.assertNotEqual(base, compute_pair_code(b"c" * 32, "ssh-ed25519 BBBB", "", True, *nonces))

    def test_key_cannot_be_swapped_after_the_commitment(self) -> None:
        installed: list[str] = []
        srv = self._listener(installed, confirm_callback=lambda _code, _ip: True)
        good = ensure_companion_ssh_key(ssh_dir=self.root / "good")["public_key"]
        swapped = ensure_companion_ssh_key(ssh_dir=self.root / "swapped")["public_key"]
        nonce = secrets.token_bytes(32)
        status, started = srv.handle_start(
            {"pin": self.PIN, "commitment": compute_pair_commitment(good, "", True, nonce)}, "127.0.0.1"
        )
        self.assertEqual(status, 200, started)
        status, _ = srv.handle_reveal(
            {
                "session_id": started["session_id"],
                "public_key": swapped,
                "allowed_subnet": "",
                "include_tailscale": True,
                "client_nonce": nonce.hex(),
            },
            "127.0.0.1",
        )
        self.assertGreaterEqual(status, 400)
        time.sleep(0.1)
        self.assertEqual(installed, [])

    def test_desktop_saves_nothing_when_the_codes_differ(self) -> None:
        srv = self._listener([])
        cfg = CompanionConfig()
        with self.assertRaises(SafetyViolationError):
            complete_pin_pairing(
                cfg,
                handheld_host="127.0.0.1",
                pin=self.PIN,
                pair_port=srv.port,
                ssh_dir=self.root / "ssh",
                confirm_callback=lambda _code: False,
            )
        self.assertEqual(cfg.host, "")
        self.assertFalse((self.root / "cfg" / "config.json").exists())


class TestCustomizedSshdConfig(_IsolatedTestCase):
    def _pair(self, answer: bool | None) -> tuple[bool, list[bool]]:
        applied: list[bool] = []
        asked: list[str] = []

        def _apply(_pub: str, _subnet: str, _tailscale: bool, *, replace_config: bool = False) -> dict[str, Any]:
            applied.append(replace_config)
            if not replace_config:
                raise CustomSshdConfigError("sshd_config has custom settings.")
            return {"ok": True, "ssh_user": "Player", "hostname": "ALLY"}

        srv = TemporaryPinPairingServer(
            bind_host="127.0.0.1",
            port=0,
            pin="482915",
            apply_key_callback=_apply,
            replace_config_prompt=None if answer is None else lambda why: asked.append(why) or answer,
        )
        srv.start_background()
        self.addCleanup(srv.stop)
        PendingPinPairing(
            handheld_host="127.0.0.1", pin="482915", pair_port=srv.port, ssh_dir=self.root / f"ssh-{answer}"
        )
        deadline = time.monotonic() + 5
        while srv.pending_approval() is None and time.monotonic() < deadline:
            time.sleep(0.02)
        pending = srv.pending_approval()
        assert pending is not None
        paired = srv.respond(pending[0], True)
        self.assertEqual(asked, [] if answer is None else ["sshd_config has custom settings."])
        return paired, applied

    def test_replaced_only_after_an_explicit_yes(self) -> None:
        self.assertEqual(self._pair(None), (False, [False]))
        self.assertEqual(self._pair(False), (False, [False]))
        self.assertEqual(self._pair(True), (True, [False, True]))

    def test_zip_launcher_asks_before_replacing(self) -> None:
        key = ensure_companion_ssh_key(ssh_dir=self.root / "ssh")["public_key"]
        raw = build_handheld_bootstrap_bundle(key, include_local_app=False)
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            lines = zf.read("1-Double-Click-To-Pair-Handheld.cmd").decode("utf-8").split("\r\n")
        self.assertEqual([ln for ln in lines if "-ReplaceExistingConfig" in ln], ['set "ALLY_REPLACE=-ReplaceExistingConfig"'])
        ask = next(i for i, ln in enumerate(lines) if ln.startswith("set /p"))
        self.assertLess(ask, lines.index(":allow_replace"))
        self.assertIn("exit /b 1", lines[ask : lines.index(":allow_replace")])


class TestSdRestoreResume(_IsolatedTestCase):
    def test_console_previews_then_runs_it_as_a_locked_job(self) -> None:
        cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.88", ssh_user="Player")
        tx = _PowerTransport(goes_offline=False)
        server, state = create_server(port=0, cfg=cfg, transport_override=tx)  # type: ignore[arg-type]
        calls: list[dict[str, Any]] = []
        locked: list[Any] = []

        def _fake(_tx: Any, **kwargs: Any) -> dict[str, Any]:
            locked.append(state.lock_manager.current_lock())
            calls.append(kwargs)
            return {"ok": True, "dry_run": kwargs["dry_run"], "drive_letter": "D", "files": 3, "staging_path": "S"}

        path = "/api/storage/resume-sd-restore"
        with _serving(server), mock.patch.object(web_server, "preview_or_resume_sd_restore", side_effect=_fake):
            status, out = _console_post(state, path, {"drive_letter": "D"})
            self.assertEqual((status, out.get("files")), (200, 3), out)
            self.assertIs(calls[0]["dry_run"], True)
            status, out = _console_post(state, path, {"drive_letter": "D", "staging_path": "S", "dry_run": False})
            self.assertEqual(status, 200, out)
            deadline = time.monotonic() + 5
            while len(calls) < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertEqual((calls[1]["dry_run"], calls[1]["staging_path"]), (False, "S"))
            self.assertIsNotNone(locked[1])


class TestPairingCmdBlocks(unittest.TestCase):
    def test_echo_inside_a_block_escapes_parentheses(self) -> None:
        import base64
        import io
        import re
        import zipfile

        from ally_companion import pairing_wizard

        blob = b"\0\0\0\x0bssh-ed25519\0\0\0 " + b"\x07" * 32
        key = "ssh-ed25519 " + base64.b64encode(blob).decode() + " test@pc"
        data = pairing_wizard.build_handheld_bootstrap_bundle(key, include_local_app=False)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            cmd = zf.read("1-Double-Click-To-Pair-Handheld.cmd").decode("utf-8")
        echoes = [line for line in cmd.splitlines() if re.match(r"\s+echo ", line)]
        self.assertTrue(echoes)
        for line in echoes:
            self.assertIsNone(re.search(r"(?<!\^)[()]", line), line)


class TestSlowNameLookups(unittest.TestCase):
    def test_a_stalled_name_lookup_does_not_stall_the_app(self) -> None:
        import threading
        import time

        from ally_companion import safety

        release = threading.Event()
        self.addCleanup(release.set)
        with mock.patch("socket.getaddrinfo", side_effect=lambda *a, **k: release.wait(20) and []):
            start = time.monotonic()
            self.assertEqual(safety.lookup_own_addresses(timeout=0.1), [])
        self.assertLess(time.monotonic() - start, 5)

    def test_servers_do_not_ask_dns_for_a_host_name(self) -> None:
        with mock.patch("socket.getfqdn", side_effect=AssertionError("DNS lookup")):
            server, _state = create_server(port=0, demo=True)
        server.server_close()


class TestCaptureViewerAndModsWorkspace(unittest.TestCase):
    def setUp(self) -> None:
        self.server, self.state = create_server(port=0, demo=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def _get(self, path: str) -> tuple[int, bytes]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.state.port}{path}", headers={"X-Ally-Token": self.state.token}
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_only_an_opened_screenshot_gets_the_larger_size_limit(self) -> None:
        self.state.demo_mode = False
        with (
            mock.patch.object(web_server, "read_media_thumbnail_bytes", return_value=(b"x", "image/png")) as read,
            mock.patch.object(web_server.ConsoleState, "make_transport", return_value=mock.Mock()),
        ):
            for query, expected in (("", None), ("&size=huge", None), ("&size=full", web_server.FULL_IMAGE_MAX_BYTES)):
                read.reset_mock()
                self.assertEqual(self._get(f"/api/media/thumbnail?id=med_0123456789abcdef0123{query}")[0], 200)
                self.assertEqual(read.call_args.kwargs.get("max_bytes"), expected)

    def test_many_captures_download_in_the_background(self) -> None:
        def finish(body: dict[str, object]) -> dict[str, object]:
            status, out = _console_post(self.state, "/api/media/export", {"background": True, **body})
            self.assertEqual(status, 200, out)
            for _ in range(200):
                job = self.state.job_manager.get(out["job"]["job_id"])
                if job.status not in ("queued", "running"):
                    return job.result
                time.sleep(0.05)
            self.fail("the job did not end")

        self.assertEqual(finish({}), {"ok": True, "preview": True})
        self.state.demo_mode = False
        answer = {"ok": True, "exported_count": 961, "skipped_count": 0, "exported": [{}] * 961, "skipped": []}
        with (
            mock.patch.object(web_server, "export_media_to_local", return_value=answer) as export,
            mock.patch.object(web_server.ConsoleState, "make_transport", return_value=mock.Mock()),
        ):
            self.assertEqual(finish({"source": "steam"}), {"ok": True, "exported_count": 961, "skipped_count": 0})
        self.assertEqual(export.call_args.kwargs["latest_count"], web_server.EVERY_CAPTURE)
        self.assertEqual(export.call_args.kwargs["source"], "steam")

    def test_preview_captures_and_mods_behave_like_real_ones(self) -> None:
        items = json.loads(self._get("/api/media")[1])["items"]
        shots = [it for it in items if it["kind"] == "screenshot"]
        for it in shots:
            status, data = self._get(f"/api/media/thumbnail?id={it['media_id']}&size=full")
            self.assertEqual((status, data[:4], len(data)), (200, b"\x89PNG", it["size_bytes"]))
        self.assertEqual(self._get("/api/media/thumbnail?id=med_ffffffffffffffffffff")[0], 404)
        _, out = _console_post(self.state, "/api/media/export", {"remote_paths": [shots[1]["media_id"]]})
        self.assertTrue(out["preview"])
        self.assertEqual([e["media_id"] for e in out["exported"]], [shots[1]["media_id"]])

        def _mods() -> dict[str, bool]:
            return {m["name"]: m["enabled"] for m in json.loads(self._get("/api/mods/installed?adapter=smapi")[1])["mods"]}

        body = {"adapter": "smapi", "mod_name": "Automate"}
        _console_post(self.state, "/api/mods/toggle", {**body, "action": "disable"})
        self.assertFalse(_mods()["Automate"])
        _console_post(self.state, "/api/mods/toggle", {**body, "action": "remove"})
        self.assertNotIn("Automate", _mods())

    def test_every_element_the_script_uses_exists(self) -> None:
        page = render_console_html("t")
        script = "".join(re.findall(r"<script[^>]*>(.*?)</script>", page, flags=re.DOTALL))
        defined = set(re.findall(r'\bid="([A-Za-z][\w-]*)"', page))
        used = set(re.findall(r'getElementById\("([\w-]+)"\)', script))
        self.assertEqual(sorted(used - defined), [])


if __name__ == "__main__":
    unittest.main()
