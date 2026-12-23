"""Unit and HTTPS integration tests for resumable 4 MiB chunked uploads, 24h GC, and Range downloads."""

from __future__ import annotations

import base64
import hashlib
import http.client
import json
import secrets
import ssl
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

import ally_companion

_LOCAL_PKG = str(_LOCAL_SRC / "ally_companion")
if (_LOCAL_SRC / "ally_companion").is_dir() and _LOCAL_PKG not in ally_companion.__path__:
    ally_companion.__path__.insert(0, _LOCAL_PKG)

from ally_companion.api.auth import sign_canonical_ed25519
from ally_companion.api.server import create_mobile_server
from ally_companion.api.transfers import (
    DEFAULT_CHUNK_SIZE,
    ChunkedTransferManager,
    InsufficientSpaceError,
    RangeNotSatisfiableError,
    TransferChecksumMismatchError,
    TransferNotFoundError,
)
from ally_companion.config import CompanionConfig
from ally_companion.safety import SafetyViolationError, sha256_file
from ally_companion.transport.base import CommandResult


class _FakeTransferTransport:
    """POSIX-backed HandheldTransport with configurable free_bytes for space-buffer tests."""

    mode_name = "local_handheld"
    target_label = "Test Handheld"

    def __init__(self, root: Path, *, free_bytes: int = 50 * 1024**3) -> None:
        self.root = root
        self.free_bytes = free_bytes
        self.user_profile = root / "Users" / "Player"
        self.backup_root = root / "AllyCompanion"
        self.emu_root = root / "Emulation"
        for sub in (
            self.backup_root / "Inbox",
            self.backup_root / "Saves",
            self.user_profile / "Downloads",
            self.user_profile / "Pictures" / "Screenshots",
            self.emu_root / "roms",
        ):
            sub.mkdir(parents=True, exist_ok=True)

    def probe(self) -> dict:
        return {"ok": True, "mode": self.mode_name}

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        return CommandResult(0, "{}", "")

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        return CommandResult(
            0,
            json.dumps(
                {
                    "username": "Player",
                    "user_profile": str(self.user_profile),
                    "steam_path": str(self.root / "Steam"),
                    "steam_libraries": [str(self.root / "Steam")],
                    "xbox_roots": [],
                    "epic_roots": [],
                    "gog_roots": [],
                    "emulation_roots": [str(self.emu_root)],
                    "volumes": [
                        {
                            "letter": "D",
                            "root": str(self.root),
                            "fs": "NTFS",
                            "label": "SD",
                            "free_bytes": self.free_bytes,
                            "total_bytes": 128 * 1024**3,
                        }
                    ],
                }
            ),
            "",
        )

    def upload_file(self, local_path: str | Path, remote_win_path: str, **kwargs) -> dict:
        src, dst = Path(local_path), Path(remote_win_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
        return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}

    def download_file(self, remote_win_path: str, local_path: str | Path, **kwargs) -> dict:
        src, dst = Path(remote_win_path), Path(local_path)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(src.read_bytes())
        return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}


class TestChunkedTransferManager(unittest.TestCase):
    def test_4mib_resumable_upload_checksum_mismatch_and_atomic_completion(self) -> None:
        self.assertEqual(DEFAULT_CHUNK_SIZE, 4 * 1024 * 1024)
        with tempfile.TemporaryDirectory() as tmp:
            tx = _FakeTransferTransport(Path(tmp) / "handheld")
            mgr = ChunkedTransferManager(
                transport_factory=lambda: tx,
                preferred_data_root_fn=lambda: str(tx.backup_root),
            )

            # Build an 8.5 MiB payload spanning 3 chunks (4 MiB + 4 MiB + 0.5 MiB)
            c0 = b"A" * DEFAULT_CHUNK_SIZE
            c1 = b"B" * DEFAULT_CHUNK_SIZE
            c2 = secrets.token_bytes(512 * 1024)
            full_payload = c0 + c1 + c2
            full_sha = hashlib.sha256(full_payload).hexdigest()

            init = mgr.init_upload(
                root="inbox",
                rel_path="packs/large_pack.zip",
                total_bytes=len(full_payload),
                sha256=full_sha,
                idempotency_key="idem-pack-1",
            )
            upload_id = init["upload_id"]
            self.assertEqual(init["chunk_size"], DEFAULT_CHUNK_SIZE)
            self.assertEqual(init["total_chunks"], 3)
            self.assertEqual(init["received_chunks"], [])
            self.assertTrue((tx.backup_root / ".ally_staging" / upload_id / "meta.json").is_file())

            # Upload chunk 0 and chunk 2 out of order, simulating interrupted Wi-Fi handoff
            mgr.put_chunk(upload_id, 0, c0, expected_chunk_sha256=hashlib.sha256(c0).hexdigest())
            mgr.put_chunk(upload_id, 2, c2, expected_chunk_sha256=hashlib.sha256(c2).hexdigest())

            # Idempotent re-init returns same upload_id and received_chunks [0, 2]
            resumed = mgr.init_upload(
                root="inbox",
                rel_path="packs/large_pack.zip",
                total_bytes=len(full_payload),
                sha256=full_sha,
                idempotency_key="idem-pack-1",
            )
            self.assertEqual(resumed["upload_id"], upload_id)
            self.assertEqual(resumed["received_chunks"], [0, 2])
            self.assertEqual(mgr.get_status(upload_id)["received_chunks"], [0, 2])

            # Completing before chunk 1 arrives is blocked
            with self.assertRaises(SafetyViolationError):
                mgr.complete_upload(upload_id)

            # Corrupted chunk 1 digest is rejected with 422 TRANSFER_CHECKSUM_MISMATCH
            with self.assertRaises(TransferChecksumMismatchError) as bad_chk:
                mgr.put_chunk(upload_id, 1, c1, expected_chunk_sha256="0" * 64)
            self.assertEqual(bad_chk.exception.status, 422)
            self.assertEqual(bad_chk.exception.code, "TRANSFER_CHECKSUM_MISMATCH")
            self.assertEqual(mgr.get_status(upload_id)["received_chunks"], [0, 2])

            # Retry chunk 1 with valid SHA-256 and complete atomically
            mgr.put_chunk(upload_id, 1, c1, expected_chunk_sha256=hashlib.sha256(c1).hexdigest())
            done = mgr.complete_upload(upload_id)
            self.assertTrue(done["ok"])
            self.assertEqual(done["sha256"], full_sha)
            self.assertEqual(done["bytes"], len(full_payload))

            dest_file = tx.backup_root / "Inbox" / "packs" / "large_pack.zip"
            self.assertTrue(dest_file.is_file())
            self.assertEqual(sha256_file(dest_file), full_sha)
            self.assertFalse((tx.backup_root / ".ally_staging" / upload_id).exists())

    def test_allowlist_traversal_space_buffer_full_sha_mismatch_and_24h_gc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            now_box = [1_766_374_000.0]
            # Only 1.5 GiB free (< 2.0 GiB required safety buffer!)
            low_space_tx = _FakeTransferTransport(
                Path(tmp) / "low_space",
                free_bytes=int(1.5 * 1024**3),
            )
            low_mgr = ChunkedTransferManager(
                transport_factory=lambda: low_space_tx,
                preferred_data_root_fn=lambda: str(low_space_tx.backup_root),
            )
            with self.assertRaises(InsufficientSpaceError):
                low_mgr.init_upload(
                    root="inbox",
                    rel_path="tiny.zip",
                    total_bytes=1024,
                    sha256="a" * 64,
                )

            tx = _FakeTransferTransport(Path(tmp) / "ok_space")
            mgr = ChunkedTransferManager(
                transport_factory=lambda: tx,
                preferred_data_root_fn=lambda: str(tx.backup_root),
                wall_time_fn=lambda: now_box[0],
            )

            # Reject non-allowlisted root, read-only save_backups root, traversal, and Windows reserved name
            for bad_root, bad_rel in (
                ("c_windows", "cmd.exe"),
                ("save_backups", "overwrite.zip"),
                ("inbox", "../escape.zip"),
                ("inbox", "CON.zip"),
                ("inbox", "/abs/path.zip"),
            ):
                with self.assertRaises(SafetyViolationError):
                    mgr.init_upload(
                        root=bad_root,
                        rel_path=bad_rel,
                        total_bytes=16,
                        sha256="b" * 64,
                    )

            # Full-file SHA-256 mismatch at complete_upload (valid chunk hash, wrong declared total sha256)
            data = b"verified-chunk-wrong-file-hash"
            wrong_total_sha = "f" * 64
            up = mgr.init_upload(
                root="inbox",
                rel_path="mismatch.bin",
                total_bytes=len(data),
                sha256=wrong_total_sha,
                chunk_size=4096,
            )
            mgr.put_chunk(
                up["upload_id"],
                0,
                data,
                expected_chunk_sha256=hashlib.sha256(data).hexdigest(),
            )
            with self.assertRaises(TransferChecksumMismatchError) as full_mis:
                mgr.complete_upload(up["upload_id"])
            self.assertEqual(full_mis.exception.status, 422)
            self.assertFalse((tx.backup_root / "Inbox" / "mismatch.bin").exists())

            # 24h GC purges expired upload folder while keeping fresh upload folder
            old_up = mgr.init_upload(
                root="inbox",
                rel_path="abandoned.bin",
                total_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                chunk_size=4096,
            )
            now_box[0] += 25 * 3600  # +25 hours
            fresh_up = mgr.init_upload(
                root="inbox",
                rel_path="active.bin",
                total_bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                chunk_size=4096,
            )
            # init_upload ran opportunistic GC; old_up should be gone and fresh_up alive
            with self.assertRaises(TransferNotFoundError):
                mgr.get_status(old_up["upload_id"])
            self.assertEqual(mgr.get_status(fresh_up["upload_id"])["upload_id"], fresh_up["upload_id"])

    def test_https_byte_range_206_partial_content_download_with_x_file_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tx = _FakeTransferTransport(root / "handheld")
            sample_bytes = bytes(range(256)) * 40  # 10,240 bytes
            expected_sha = hashlib.sha256(sample_bytes).hexdigest()
            save_zip = tx.backup_root / "Saves" / "Snap_01.zip"
            save_zip.write_bytes(sample_bytes)

            cfg = CompanionConfig(mode="local_handheld", data_root=str(tx.backup_root))
            server, state = create_mobile_server(
                role="handheld",
                bind_host="127.0.0.1",
                port=0,
                cfg=cfg,
                tls_dir=root / "tls",
                devices_path=root / "paired_devices.json",
                transport_override=tx,
            )
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()

            try:
                sk = Ed25519PrivateKey.generate()
                pub_b64 = (
                    base64.urlsafe_b64encode(
                        sk.public_key().public_bytes(
                            serialization.Encoding.Raw,
                            serialization.PublicFormat.Raw,
                        )
                    )
                    .rstrip(b"=")
                    .decode("ascii")
                )
                sess = state.pairing_manager.start_pairing(
                    spki_sha256_b64url=state.tls_identity.spki_sha256_b64url,
                    endpoints=[f"https://127.0.0.1:{state.port}"],
                )
                paired = state.pairing_manager.complete_pairing(
                    pairing_token=sess.pairing_token,
                    client_name="Range Tester",
                    platform="android",
                    ed25519_pubkey_b64=pub_b64,
                )
                client_id = paired["client_id"]

                client_ctx = ssl.create_default_context()
                client_ctx.check_hostname = False
                client_ctx.verify_mode = ssl.CERT_NONE

                def _authed_get(path_q: str, extra_headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], bytes]:
                    import time as _time

                    ts_ms = int(_time.time() * 1000)
                    nonce = secrets.token_hex(16)
                    sig = sign_canonical_ed25519(
                        sk,
                        method="GET",
                        raw_path_and_query=path_q,
                        timestamp_ms=ts_ms,
                        nonce=nonce,
                    )
                    hdrs = {
                        "X-Ally-Client-Id": client_id,
                        "X-Ally-Timestamp": str(ts_ms),
                        "X-Ally-Nonce": nonce,
                        "X-Ally-Signature": sig,
                        **(extra_headers or {}),
                    }
                    conn = http.client.HTTPSConnection("127.0.0.1", state.port, context=client_ctx, timeout=60)
                    try:
                        conn.request("GET", path_q, headers=hdrs)
                        resp = conn.getresponse()
                        data = resp.read()
                        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, data
                    finally:
                        conn.close()

                dl_url = "/api/v1/transfers/downloads?root=save_backups&path=Snap_01.zip"

                # Slice 1: bytes=0-4095 -> 206 Partial Content
                st1, h1, b1 = _authed_get(dl_url, {"Range": "bytes=0-4095"})
                self.assertEqual(st1, 206)
                self.assertEqual(h1.get("x-file-sha256"), expected_sha)
                self.assertEqual(h1.get("content-range"), f"bytes 0-4095/{len(sample_bytes)}")
                self.assertEqual(b1, sample_bytes[:4096])

                # Slice 2: bytes=4096- -> remaining bytes
                st2, h2, b2 = _authed_get(dl_url, {"Range": "bytes=4096-"})
                self.assertEqual(st2, 206)
                self.assertEqual(h2.get("x-file-sha256"), expected_sha)
                self.assertEqual(b1 + b2, sample_bytes)
                self.assertEqual(hashlib.sha256(b1 + b2).hexdigest(), expected_sha)

                # Invalid range -> 416 Range Not Satisfiable
                st_bad, h_bad, _ = _authed_get(dl_url, {"Range": "bytes=999999-1000000"})
                self.assertEqual(st_bad, 416)
                self.assertEqual(h_bad.get("content-range"), f"bytes */{len(sample_bytes)}")
                self.assertIsNotNone(RangeNotSatisfiableError)
            finally:
                server.shutdown()
                server.server_close()


    def test_bridge_range_download_caching_and_directory_save_snapshot_on_demand_zip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            # 1. Local directory-backed save snapshot (<Saves>/NativeFolders_20261221/snapshot_manifest.json)
            # downloaded as NativeFolders_20261221.zip via prepare_download
            local_tx = _FakeTransferTransport(root / "local_hh")
            snap_dir = local_tx.backup_root / "Saves" / "NativeFolders_20261221"
            (snap_dir / "0_Stardew_Valley").mkdir(parents=True)
            (snap_dir / "0_Stardew_Valley" / "Farm_Save").write_bytes(b"<SaveGame>Day42</SaveGame>")
            (snap_dir / "snapshot_manifest.json").write_text(
                json.dumps({"snapshot_id": "NativeFolders_20261221", "kind": "native_folders", "folders": []}),
                encoding="utf-8",
            )
            local_mgr = ChunkedTransferManager(
                transport_factory=lambda: local_tx,
                preferred_data_root_fn=lambda: str(local_tx.backup_root),
            )
            plan_snap = local_mgr.prepare_download(
                root="save_backups",
                rel_path="NativeFolders_20261221.zip",
            )
            snap_zip_bytes = b"".join(plan_snap.iter_chunks())
            self.assertGreater(len(snap_zip_bytes), 32)
            self.assertEqual(hashlib.sha256(snap_zip_bytes).hexdigest(), plan_snap.file_sha256)

            # 2. Remote SSH PC Bridge mode (is_local=False): sequential Range requests pull file over SSH ONCE
            class _BridgeSshSimTransport:
                mode_name = "remote_ssh"
                target_label = "Remote SSH Sim"

                def __init__(self, backing_root: Path) -> None:
                    self.backing_root = backing_root
                    self.download_calls = 0
                    (backing_root / "Inbox").mkdir(parents=True, exist_ok=True)

                def probe(self) -> dict:
                    return {"ok": True, "mode": self.mode_name}

                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    return CommandResult(0, "{}", "")

                def _map_win(self, p: str) -> str:
                    base_posix = self.backing_root.as_posix()
                    return p.replace("D:\\AllyCompanion\\", f"{base_posix}/").replace(
                        "D:\\AllyCompanion", base_posix
                    ).replace("\\", "/")

                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    import subprocess as _sp

                    if "probe_volumes_fallback" in script or '"volumes": vols' in script or "steam_path" in script:
                        return CommandResult(
                            0,
                            json.dumps(
                                {
                                    "username": "Player",
                                    "user_profile": r"C:\Users\Player",
                                    "steam_path": "",
                                    "steam_libraries": [],
                                    "xbox_roots": [],
                                    "epic_roots": [],
                                    "gog_roots": [],
                                    "emulation_roots": [],
                                    "volumes": [
                                        {
                                            "letter": "D",
                                            "root": "D:\\",
                                            "fs": "NTFS",
                                            "label": "SD",
                                            "free_bytes": 50 * 1024**3,
                                            "total_bytes": 128 * 1024**3,
                                        }
                                    ],
                                }
                            ),
                            "",
                        )
                    import re as _re

                    mapped = _re.sub(
                        r'D:(?:\\\\|\\)AllyCompanion((?:(?:\\\\|\\)[^"\'\\\r\n]+)*)',
                        lambda m: self.backing_root.as_posix() + m.group(1).replace("\\\\", "/").replace("\\", "/"),
                        script,
                    )
                    proc = _sp.run(
                        [sys.executable, "-X", "utf8", "-u", "-"],
                        input=mapped,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=timeout,
                        check=False,
                    )
                    return CommandResult(proc.returncode, proc.stdout, proc.stderr)

                def download_file(self, remote_win_path: str, local_path: str | Path, **kwargs) -> dict:
                    self.download_calls += 1
                    src = Path(self._map_win(remote_win_path))
                    dst = Path(local_path)
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(src.read_bytes())
                    return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}

            bridge_tx = _BridgeSshSimTransport(root / "remote_hh")
            remote_blob = secrets.token_bytes(12 * 1024)
            remote_file = root / "remote_hh" / "Inbox" / "archive.bin"
            remote_file.write_bytes(remote_blob)

            bridge_mgr = ChunkedTransferManager(
                transport_factory=lambda: bridge_tx,
                preferred_data_root_fn=lambda: r"D:\AllyCompanion",
                bridge_staging_root=root / "bridge_stage",
            )
            p1 = bridge_mgr.prepare_download(root="inbox", rel_path="archive.bin", range_header="bytes=0-4095")
            p2 = bridge_mgr.prepare_download(root="inbox", rel_path="archive.bin", range_header="bytes=4096-8191")
            p3 = bridge_mgr.prepare_download(root="inbox", rel_path="archive.bin", range_header="bytes=8192-")
            assembled = b"".join(p1.iter_chunks()) + b"".join(p2.iter_chunks()) + b"".join(p3.iter_chunks())
            self.assertEqual(assembled, remote_blob)
            self.assertEqual(bridge_tx.download_calls, 1)

            # Updating remote file invalidates bridge cache on next download
            updated_blob = b"UPDATED_PAYLOAD_AFTER_EDIT"
            remote_file.write_bytes(updated_blob)
            p4 = bridge_mgr.prepare_download(root="inbox", rel_path="archive.bin")
            self.assertEqual(b"".join(p4.iter_chunks()), updated_blob)
            self.assertEqual(bridge_tx.download_calls, 2)


if __name__ == "__main__":
    unittest.main()
