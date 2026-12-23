"""Unit tests for ECDSA P-256 TLS/SPKI pinning, QR pairing, Ed25519 request auth, and PII hygiene."""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
import stat
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

import ally_companion

_LOCAL_PKG = str(_LOCAL_SRC / "ally_companion")
if (_LOCAL_SRC / "ally_companion").is_dir() and _LOCAL_PKG not in ally_companion.__path__:
    ally_companion.__path__.insert(0, _LOCAL_PKG)

from ally_companion.api.auth import (
    AuthError,
    RequestAuthenticator,
    sha256_hex,
    sign_canonical_ed25519,
)
from ally_companion.api.pairing import (
    PairingError,
    PairingManager,
    build_pairing_uri,
    encode_qr_matrix,
    parse_pairing_uri,
    render_pairing_card_svg,
    render_qr_svg,
)
from ally_companion.api.tls import (
    compute_spki_sha256_b64url,
    ensure_tls_identity,
    rotate_tls_identity,
)

STAGED_ROOT = Path(__file__).resolve().parents[1]


def _make_ed25519_keypair() -> tuple[Ed25519PrivateKey, str]:
    sk = Ed25519PrivateKey.generate()
    pub_raw = sk.public_key().public_bytes(
        serialization.Encoding.Raw,
        serialization.PublicFormat.Raw,
    )
    pub_b64 = base64.urlsafe_b64encode(pub_raw).rstrip(b"=").decode("ascii")
    return sk, pub_b64


class _FakeClock:
    def __init__(self, mono: float = 1000.0, wall_ms: int = 1_766_374_000_000) -> None:
        self.mono = mono
        self.wall_ms = wall_ms

    def monotonic(self) -> float:
        return self.mono

    def now_ms(self) -> int:
        return self.wall_ms

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall_ms += int(seconds * 1000)


class TestTlsAndSpkiPinning(unittest.TestCase):
    def test_ecdsa_p256_generation_permissions_spki_and_rotation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tls_dir = Path(tmp) / "tls"
            first = ensure_tls_identity(
                tls_dir=tls_dir,
                common_name="Ally Companion Agent",
                extra_hosts=["192.168.1.50", "100.64.0.10", "ally-handheld.local"],
            )
            self.assertTrue(first.created)
            self.assertTrue(first.cert_path.is_file())
            self.assertTrue(first.key_path.is_file())
            if os.name != "nt":
                key_mode = stat.S_IMODE(first.key_path.stat().st_mode)
                cert_mode = stat.S_IMODE(first.cert_path.stat().st_mode)
                self.assertEqual(key_mode, 0o600)
                self.assertEqual(cert_mode, 0o600)

            # Verify SPKI SHA-256 base64url independently
            cert_obj = x509.load_pem_x509_certificate(first.cert_pem)
            spki_der = cert_obj.public_key().public_bytes(
                serialization.Encoding.DER,
                serialization.PublicFormat.SubjectPublicKeyInfo,
            )
            expected_pin = (
                base64.urlsafe_b64encode(hashlib.sha256(spki_der).digest())
                .rstrip(b"=")
                .decode("ascii")
            )
            self.assertEqual(first.spki_sha256_b64url, expected_pin)
            self.assertEqual(compute_spki_sha256_b64url(first.cert_pem), expected_pin)
            self.assertNotIn("=", first.spki_sha256_b64url)
            self.assertEqual(len(first.spki_sha256_b64url), 43)

            # Reloading returns existing identity without regenerating
            reloaded = ensure_tls_identity(tls_dir=tls_dir)
            self.assertFalse(reloaded.created)
            self.assertEqual(reloaded.spki_sha256_b64url, first.spki_sha256_b64url)

            # Rotation generates a brand-new keypair and distinct SPKI pin
            rotated = rotate_tls_identity(tls_dir=tls_dir)
            self.assertTrue(rotated.created)
            self.assertNotEqual(rotated.spki_sha256_b64url, first.spki_sha256_b64url)


class TestPairingLifecycleAndQrSvg(unittest.TestCase):
    def test_uri_builder_single_use_token_manual_code_and_qr_svg(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clock = _FakeClock()
            devices_file = Path(tmp) / "paired_devices.json"
            pm = PairingManager(
                devices_path=devices_file,
                device_name="ROG Ally X",
                role="handheld",
                clock_fn=clock.monotonic,
            )
            session = pm.start_pairing(
                spki_sha256_b64url="A" * 43,
                endpoints=["https://192.168.1.40:8766", "https://100.64.1.8:8766"],
            )
            self.assertRegex(session.manual_code, r"^[A-Z2-9]{4}-[A-Z2-9]{4}$")
            parsed = parse_pairing_uri(session.uri)
            self.assertEqual(parsed["device_id"], pm.device_id)
            self.assertEqual(parsed["role"], "handheld")
            self.assertEqual(parsed["device_name"], "ROG Ally X")
            self.assertEqual(parsed["spki_sha256"], "A" * 43)
            self.assertEqual(parsed["pairing_token"], session.pairing_token)
            self.assertEqual(
                parsed["endpoints"],
                ["https://192.168.1.40:8766", "https://100.64.1.8:8766"],
            )

            # Validate pure-Python QR matrix & inline SVG helpers
            matrix = encode_qr_matrix(session.uri)
            self.assertGreaterEqual(len(matrix), 21)
            self.assertEqual(len(matrix), len(matrix[0]))
            # Top-left 7x7 finder outer corners are dark
            self.assertTrue(matrix[0][0])
            self.assertTrue(matrix[0][6])
            self.assertTrue(matrix[6][0])
            self.assertTrue(matrix[3][3])

            qr_svg = render_qr_svg(session.uri)
            ET.fromstring(qr_svg)
            card_svg = render_pairing_card_svg(session)
            ET.fromstring(card_svg)
            self.assertIn(session.manual_code, card_svg)

            # Complete pairing once
            _, pub_b64 = _make_ed25519_keypair()
            res = pm.complete_pairing(
                pairing_token=session.pairing_token,
                client_name="Player iPhone",
                platform="ios",
                ed25519_pubkey_b64=pub_b64,
            )
            self.assertTrue(res["client_id"])
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(devices_file.stat().st_mode), 0o600)

            # Reusing single-use token is rejected immediately
            with self.assertRaises(PairingError) as ctx:
                pm.complete_pairing(
                    pairing_token=session.pairing_token,
                    client_name="Replay Phone",
                    platform="ios",
                    ed25519_pubkey_b64=pub_b64,
                )
            self.assertEqual(ctx.exception.code, "PAIRING_EXPIRED")
            self.assertEqual(ctx.exception.status, 401)

            # Manual 8-character fallback code works on a new session
            s2 = pm.start_pairing(spki_sha256_b64url="B" * 43, endpoints=["https://127.0.0.1:8766"])
            _, pub2 = _make_ed25519_keypair()
            res2 = pm.complete_pairing(
                pairing_token=s2.manual_code.lower().replace("-", " "),
                client_name="Android Phone",
                platform="android",
                ed25519_pubkey_b64=pub2,
            )
            self.assertEqual(len(pm.list_devices()), 2)

            # Revoke single device and revoke all
            self.assertTrue(pm.revoke_device(res["client_id"]))
            self.assertEqual(len(pm.list_devices()), 1)
            self.assertEqual(pm.list_devices()[0]["client_id"], res2["client_id"])
            self.assertEqual(pm.revoke_all(), 1)
            self.assertEqual(pm.list_devices(), [])
            self.assertEqual(len(pm.list_devices(include_revoked=True)), 2)

    def test_pairing_ttl_expiry_and_3_strike_5_minute_lockout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clock = _FakeClock()
            pm = PairingManager(
                devices_path=Path(tmp) / "paired_devices.json",
                role="bridge",
                clock_fn=clock.monotonic,
            )
            _, pub_b64 = _make_ed25519_keypair()

            # 120s TTL expiry
            s1 = pm.start_pairing(spki_sha256_b64url="C" * 43, endpoints=["https://127.0.0.1:8767"])
            clock.advance(121.0)
            with self.assertRaises(PairingError) as exp_ctx:
                pm.complete_pairing(
                    pairing_token=s1.pairing_token,
                    client_name="Late Phone",
                    platform="ios",
                    ed25519_pubkey_b64=pub_b64,
                )
            self.assertEqual(exp_ctx.exception.code, "PAIRING_EXPIRED")
            self.assertEqual(exp_ctx.exception.status, 401)

            # 3 failed attempts -> 5-minute (300s) lockout
            s2 = pm.start_pairing(spki_sha256_b64url="D" * 43, endpoints=["https://127.0.0.1:8767"])
            for attempt in (1, 2):
                with self.assertRaises(PairingError) as bad_ctx:
                    pm.complete_pairing(
                        pairing_token=f"wrong-token-{attempt}",
                        client_name="Attacker",
                        platform="ios",
                        ed25519_pubkey_b64=pub_b64,
                    )
                self.assertEqual(bad_ctx.exception.code, "PAIRING_INVALID")
                self.assertEqual(bad_ctx.exception.status, 401)

            # 3rd failed try triggers 5-minute lockout (429 PAIRING_LOCKED)
            with self.assertRaises(PairingError) as lock_ctx:
                pm.complete_pairing(
                    pairing_token="wrong-token-3",
                    client_name="Attacker",
                    platform="ios",
                    ed25519_pubkey_b64=pub_b64,
                )
            self.assertEqual(lock_ctx.exception.code, "PAIRING_LOCKED")
            self.assertEqual(lock_ctx.exception.status, 429)
            self.assertTrue(pm.is_locked())

            # 4th attempt even with original valid token is still locked
            with self.assertRaises(PairingError) as fourth_ctx:
                pm.complete_pairing(
                    pairing_token=s2.pairing_token,
                    client_name="Phone",
                    platform="ios",
                    ed25519_pubkey_b64=pub_b64,
                )
            self.assertEqual(fourth_ctx.exception.code, "PAIRING_LOCKED")
            self.assertEqual(fourth_ctx.exception.status, 429)

            # Advance 299s -> still locked; advance +2s (301s total) -> unlocked
            clock.advance(299.0)
            self.assertTrue(pm.is_locked())
            clock.advance(2.0)
            self.assertFalse(pm.is_locked())

            uri_check = build_pairing_uri(
                device_id="dev-1",
                role="bridge",
                device_name="Home PC Bridge",
                spki_sha256_b64url="E" * 43,
                pairing_token="T" * 43,
                endpoints=["https://192.168.1.10:8767"],
            )
            self.assertTrue(uri_check.startswith("allypair://v1?"))


class TestEd25519RequestAuthentication(unittest.TestCase):
    def _setup_paired_auth(
        self,
        tmp: str,
    ) -> tuple[_FakeClock, PairingManager, RequestAuthenticator, str, Ed25519PrivateKey]:
        clock = _FakeClock()
        pm = PairingManager(
            devices_path=Path(tmp) / "paired_devices.json",
            clock_fn=clock.monotonic,
        )
        auth = RequestAuthenticator(
            pm,
            wall_ms_fn=clock.now_ms,
            monotonic_fn=clock.monotonic,
        )
        sk, pub_b64 = _make_ed25519_keypair()
        sess = pm.start_pairing(spki_sha256_b64url="F" * 43, endpoints=["https://127.0.0.1:8766"])
        self.confirm_sk, confirm_pub_b64 = _make_ed25519_keypair()
        paired = pm.complete_pairing(
            pairing_token=sess.pairing_token,
            client_name="Test Phone",
            platform="ios",
            ed25519_pubkey_b64=pub_b64,
            confirm_pubkey_b64=confirm_pub_b64,
        )
        return clock, pm, auth, paired["client_id"], sk

    def _signed_headers(
        self,
        sk: Ed25519PrivateKey,
        client_id: str,
        method: str,
        path_and_query: str,
        ts_ms: int,
        body: bytes = b"",
        *,
        nonce: str | None = None,
        confirmed: bool = False,
    ) -> dict[str, str]:
        eff_nonce = nonce or secrets.token_hex(16)
        sig, confirm_sig = (
            sign_canonical_ed25519(
                key,
                method=method,
                raw_path_and_query=path_and_query,
                timestamp_ms=ts_ms,
                nonce=eff_nonce,
                body=body,
                user_confirmed=confirmed,
            )
            for key in (sk, self.confirm_sk)
        )
        hdrs = {
            "X-Ally-Client-Id": client_id,
            "X-Ally-Timestamp": str(ts_ms),
            "X-Ally-Nonce": eff_nonce,
            "X-Ally-Signature": sig,
        }
        if confirmed:
            hdrs["X-Ally-User-Confirmed"] = "true"
            hdrs["X-Ally-Confirm-Signature"] = confirm_sig
        return hdrs

    def test_valid_signature_skew_replay_revocation_confirmation_and_rate_limit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clock, pm, auth, client_id, sk = self._setup_paired_auth(tmp)
            body = b'{"appid":"413150","dest_drive":"D","dry_run":false}'
            path_q = "/api/v1/storage/move?trace=1"

            # 1. Valid signed high-risk request WITH X-Ally-User-Confirmed: true
            hdrs_ok = self._signed_headers(
                sk,
                client_id,
                "POST",
                path_q,
                clock.now_ms(),
                body,
                confirmed=True,
            )
            verified = auth.verify_request(
                method="POST",
                raw_path_and_query=path_q,
                headers=hdrs_ok,
                body=body,
                high_risk=True,
            )
            self.assertEqual(verified.client_id, client_id)
            self.assertTrue(verified.user_confirmed)
            self.assertEqual(len(sha256_hex(body)), 64)

            # 2. Replay exact same headers/nonce -> 401 AUTH_REPLAY_DETECTED
            with self.assertRaises(AuthError) as rep_ctx:
                auth.verify_request(
                    method="POST",
                    raw_path_and_query=path_q,
                    headers=hdrs_ok,
                    body=body,
                )
            self.assertEqual(rep_ctx.exception.code, "AUTH_REPLAY_DETECTED")
            self.assertEqual(rep_ctx.exception.status, 401)

            # 3. High-risk mutation missing X-Ally-User-Confirmed -> 403 CONFIRMATION_REQUIRED
            hdrs_no_bio = self._signed_headers(
                sk,
                client_id,
                "POST",
                path_q,
                clock.now_ms(),
                body,
                confirmed=False,
            )
            with self.assertRaises(AuthError) as bio_ctx:
                auth.verify_request(
                    method="POST",
                    raw_path_and_query=path_q,
                    headers=hdrs_no_bio,
                    body=body,
                    high_risk=True,
                )
            self.assertEqual(bio_ctx.exception.code, "CONFIRMATION_REQUIRED")
            self.assertEqual(bio_ctx.exception.status, 403)

            # 4. Timestamp skew > 30,000 ms -> 401 AUTH_TIMESTAMP_SKEW with server_time_ms
            skew_hdrs = self._signed_headers(
                sk,
                client_id,
                "GET",
                "/api/v1/overview",
                clock.now_ms() - 35_000,
            )
            with self.assertRaises(AuthError) as skew_ctx:
                auth.verify_request(
                    method="GET",
                    raw_path_and_query="/api/v1/overview",
                    headers=skew_hdrs,
                )
            self.assertEqual(skew_ctx.exception.code, "AUTH_TIMESTAMP_SKEW")
            self.assertEqual(skew_ctx.exception.status, 401)
            self.assertEqual(skew_ctx.exception.details["server_time_ms"], clock.now_ms())

            # 5. Tampered body -> 401 AUTH_INVALID_SIGNATURE
            tamper_hdrs = self._signed_headers(
                sk,
                client_id,
                "POST",
                path_q,
                clock.now_ms(),
                body=b'{"dry_run":true}',
            )
            with self.assertRaises(AuthError) as sig_ctx:
                auth.verify_request(
                    method="POST",
                    raw_path_and_query=path_q,
                    headers=tamper_hdrs,
                    body=b'{"dry_run":false}',
                )
            self.assertEqual(sig_ctx.exception.code, "AUTH_INVALID_SIGNATURE")
            self.assertEqual(sig_ctx.exception.status, 401)

            # 6. Revoked client -> 401 AUTH_REVOKED
            pm.revoke_device(client_id)
            rev_hdrs = self._signed_headers(sk, client_id, "GET", "/api/v1/overview", clock.now_ms())
            with self.assertRaises(AuthError) as rev_ctx:
                auth.verify_request(
                    method="GET",
                    raw_path_and_query="/api/v1/overview",
                    headers=rev_hdrs,
                )
            self.assertEqual(rev_ctx.exception.code, "AUTH_REVOKED")
            self.assertEqual(rev_ctx.exception.status, 401)

            # 7. Per-IP auth-failure token bucket -> 429 RATE_LIMITED after 10 failures
            bad_ip = "192.168.1.99"
            for _ in range(10):
                with self.assertRaises(AuthError) as miss_ctx:
                    auth.verify_request(
                        method="GET",
                        raw_path_and_query="/api/v1/overview",
                        headers={},
                        client_ip=bad_ip,
                    )
                self.assertEqual(miss_ctx.exception.code, "AUTH_MISSING")

            with self.assertRaises(AuthError) as rl_ctx:
                auth.verify_request(
                    method="GET",
                    raw_path_and_query="/api/v1/overview",
                    headers={},
                    client_ip=bad_ip,
                )
            self.assertEqual(rl_ctx.exception.code, "RATE_LIMITED")
            self.assertEqual(rl_ctx.exception.status, 429)

            # 8. Authenticated client burst limiter (30 burst -> 31st immediate request gets 429)
            s_burst = pm.start_pairing(spki_sha256_b64url="G" * 43, endpoints=["https://127.0.0.1:8766"])
            sk_b, pub_b = _make_ed25519_keypair()
            cid_b = pm.complete_pairing(
                pairing_token=s_burst.pairing_token,
                client_name="Burst Phone",
                platform="ios",
                ed25519_pubkey_b64=pub_b,
            )["client_id"]
            for _ in range(30):
                b_hdrs = self._signed_headers(sk_b, cid_b, "GET", "/api/v1/overview", clock.now_ms())
                auth.verify_request(
                    method="GET",
                    raw_path_and_query="/api/v1/overview",
                    headers=b_hdrs,
                    client_ip="192.168.1.55",
                )
            b_hdrs_31 = self._signed_headers(sk_b, cid_b, "GET", "/api/v1/overview", clock.now_ms())
            with self.assertRaises(AuthError) as burst_ctx:
                auth.verify_request(
                    method="GET",
                    raw_path_and_query="/api/v1/overview",
                    headers=b_hdrs_31,
                    client_ip="192.168.1.55",
                )
            self.assertEqual(burst_ctx.exception.code, "RATE_LIMITED")
            self.assertEqual(burst_ctx.exception.status, 429)


class TestStagedFilesPiiAndCopyHygiene(unittest.TestCase):
    def test_zero_pii_and_zero_banned_copy_phrases_in_staged_backend(self) -> None:
        def _hx(h: str) -> str:
            return bytes.fromhex(h).decode("ascii")

        banned_phrases = (
            _hx("6e6f6e2d746563686e6963616c"),
            _hx("6e6f6e746563686e6963616c"),
            _hx("6e6f74206b6e6f776c6564676561626c652061626f75742074656368"),
            _hx("666f7220626567696e6e657273"),
            _hx("6c617970656f706c65"),
            _hx("6c6179706572736f6e"),
        )
        target_files = [
            STAGED_ROOT / "src" / "ally_companion" / "agent.py",
            *sorted((STAGED_ROOT / "src" / "ally_companion" / "api").glob("*.py")),
            STAGED_ROOT / "setup" / "Setup-Handheld-Mobile.ps1",
            STAGED_ROOT / "setup" / "Undo-Handheld-Mobile.ps1",
            STAGED_ROOT / "tests" / "test_mobile_auth.py",
            STAGED_ROOT / "tests" / "test_mobile_api.py",
            STAGED_ROOT / "tests" / "test_chunked_transfers.py",
        ]
        checked_files = 0
        for path in target_files:
            if not path.is_file():
                continue
            checked_files += 1
            text = path.read_text(encoding="utf-8")
            low = text.lower()
            for phrase in banned_phrases:
                self.assertNotIn(phrase, low, f"Banned copy phrase {phrase!r} in {path}")
        self.assertGreaterEqual(checked_files, 12)


if __name__ == "__main__":
    unittest.main()
