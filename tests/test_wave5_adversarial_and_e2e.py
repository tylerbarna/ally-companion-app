"""Wave 5 adversarial, JS/route contract, Web-to-Mobile pairing, rollback, and driver-safety E2E tests."""

from __future__ import annotations

import ast
import base64
import contextlib
import http.client
import io
import json
import os
import re
import secrets
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import tokenize
import unittest
import urllib.parse
from pathlib import Path
from typing import Any
from unittest import mock

from cryptography import x509
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

_LOCAL_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_LOCAL_SRC) not in sys.path:
    sys.path.insert(0, str(_LOCAL_SRC))

import ally_companion
from ally_companion import provisioning
from ally_companion.api.auth import sign_canonical_ed25519
from ally_companion.api.server import create_mobile_server
from ally_companion.api.tls import compute_spki_sha256_b64url
from ally_companion.discovery.paths import DiscoveredEnvironment
from ally_companion.features.cleaner import FORBIDDEN_CACHE_MARKERS
from ally_companion.features.presets import PRESET_DEFINITIONS
from ally_companion.features.storage import preview_or_move_steam_game, run_steam_move_with_progress
from ally_companion.jobs import JobManager, ProgressReporter
from ally_companion.safety import (
    SafetyViolationError,
    record_rollback_manifest,
    restore_rollback_manifest,
)
from ally_companion.transport.base import CommandResult
from ally_companion.web.server import create_server
from ally_companion.web.ui import render_console_html

REPO_ROOT = Path(__file__).resolve().parents[1]


def _resolve_node_binary() -> str:
    candidates = [
        "/opt/anaconda3/bin/node",
        shutil.which("node") or "",
    ]
    if os.name == "nt":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        lad = os.environ.get("LOCALAPPDATA", "")
        nvm = os.environ.get("NVM_SYMLINK", "")
        candidates.extend([
            str(Path(pf) / "nodejs" / "node.exe") if pf else "",
            str(Path(lad) / "Programs" / "nodejs" / "node.exe") if lad else "",
            str(Path(nvm) / "node.exe") if nvm else "",
        ])
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and (os.name == "nt" or os.access(candidate, os.X_OK)):
            return candidate
    if os.name == "nt":
        raise unittest.SkipTest("Node.js binary is not installed in this Windows environment.")
    raise AssertionError("Node.js binary (/opt/anaconda3/bin/node or PATH node) is required for JS syntax verification.")


def _extract_inline_scripts(html_source: str) -> list[str]:
    scripts: list[str] = []
    for match in re.finditer(
        r"<script\b([^>]*)>(.*?)</script>",
        html_source,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        attrs = match.group(1) or ""
        body = match.group(2) or ""
        if re.search(r"\bsrc\s*=", attrs, flags=re.IGNORECASE):
            continue
        if "application/json" in attrs.lower():
            continue
        if body.strip():
            scripts.append(body)
    return scripts


def _find_fstring_backslash_expressions(py_source: str) -> list[tuple[int, str]]:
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


class TestWave5AdversarialAndEndToEnd(unittest.TestCase):
    def setUp(self) -> None:
        self._cfg_tmp = tempfile.TemporaryDirectory()
        self._prev_cfg = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
        os.environ["ALLY_COMPANION_CONFIG_DIR"] = self._cfg_tmp.name

    def tearDown(self) -> None:
        if self._prev_cfg is None:
            os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
        else:
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = self._prev_cfg
        self._cfg_tmp.cleanup()

    def test_embedded_web_console_javascript_syntax_via_node(self) -> None:
        node_bin = _resolve_node_binary()
        rendered_console = render_console_html("test-session-token-12345", auto_open_wizard=True)
        console_scripts = _extract_inline_scripts(rendered_console)
        self.assertGreaterEqual(len(console_scripts), 1)

        tricky_console = render_console_html('tok"\\</script>\nline2')
        self.assertNotIn("</script>\nline2", tricky_console)
        tricky_scripts = _extract_inline_scripts(tricky_console)

        # Verify catalog URL scheme guard prevents javascript: href injection in Web Console UI
        self.assertIn("safeHttpsUrl", rendered_console)
        self.assertNotIn('href="${esc(c.download_url)}"', rendered_console)

        js_sources: list[tuple[str, str]] = [
            *[(f"web_console_inline_{idx}.js", body) for idx, body in enumerate(console_scripts)],
            *[(f"web_console_tricky_{idx}.js", body) for idx, body in enumerate(tricky_scripts)],
        ]

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            for label, src in js_sources:
                js_path = tmp_dir / label.replace("/", "_")
                js_path.write_text(src, encoding="utf-8")
                chk = subprocess.run(
                    [node_bin, "--check", str(js_path)],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                self.assertEqual(
                    chk.returncode,
                    0,
                    f"JavaScript syntax check failed for {label}:\n{chk.stderr or chk.stdout}",
                )

    def test_web_console_api_route_contract_alignment(self) -> None:
        rendered_console = render_console_html("route-contract-token")
        server_src = (REPO_ROOT / "src" / "ally_companion" / "web" / "server.py").read_text(encoding="utf-8")

        # Extract all backend /api/... routes handled in web/server.py
        backend_routes = set(re.findall(r'["\'](/api/[a-zA-Z0-9_/-]+)["\']', server_src))
        self.assertGreaterEqual(len(backend_routes), 35)

        # Extract all frontend /api/... literals referenced in api(...), fetch(...), or window.location
        ui_raw_routes = re.findall(r'["\'`](/api/[a-zA-Z0-9_/-]+)', rendered_console)
        self.assertGreaterEqual(len(ui_raw_routes), 30)

        for route in sorted(set(ui_raw_routes)):
            clean_route = route.rstrip("/")
            matched = (
                clean_route in backend_routes
                or any(
                    b.endswith("/") and clean_route.startswith(b.rstrip("/"))
                    for b in backend_routes
                )
                or any(clean_route.startswith(b + "/") for b in backend_routes)
            )
            self.assertTrue(
                matched,
                f"Frontend Web Console references {clean_route!r} which has no matching handler in web/server.py",
            )

    def test_web_console_mobile_pairing_san_qr_redemption_and_cross_process_revocation(self) -> None:
        web_srv, web_state = create_server(port=0, demo=True)
        web_port = int(web_srv.server_address[1])
        token = web_state.token
        web_thread = threading.Thread(target=web_srv.serve_forever, daemon=True)
        web_thread.start()

        # Also start a separate MobileTLSHTTPServer sharing ALLY_COMPANION_CONFIG_DIR to prove
        # cross-process pending session redemption AND immediate cross-process revocation!
        ext_mobile_srv, ext_mobile_state = create_mobile_server(
            role="bridge",
            bind_host="127.0.0.1",
            port=0,
            demo=True,
        )
        ext_mobile_thread = threading.Thread(target=ext_mobile_srv.serve_forever, daemon=True)
        ext_mobile_thread.start()
        web_state.mobile_bind_host = "127.0.0.1"
        web_state.mobile_port = ext_mobile_state.port

        def _web_json(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
            conn = http.client.HTTPConnection("127.0.0.1", web_port, timeout=60)
            try:
                raw = json.dumps(body).encode("utf-8") if body is not None else b""
                hdrs = {
                    "Host": f"127.0.0.1:{web_port}",
                    "Origin": f"http://127.0.0.1:{web_port}",
                    "X-Ally-Token": token,
                }
                if body is not None:
                    hdrs["Content-Type"] = "application/json"
                conn.request(method, path, body=raw, headers=hdrs)
                resp = conn.getresponse()
                txt = resp.read().decode("utf-8")
                return resp.status, (json.loads(txt) if txt else {})
            finally:
                conn.close()

        try:
            # 1. Start mobile pairing from Web Console on the external bridge port
            st_pair, pair_data = _web_json(
                "POST",
                "/api/mobile/pair-start",
                {"role": "bridge", "port": ext_mobile_state.port},
            )
            self.assertEqual(st_pair, 200, pair_data)
            self.assertTrue(pair_data["ok"])
            self.assertTrue(pair_data["uri"].startswith("allypair://v1?"))

            # Verify TLS certificate SANs include non-loopback advertised LAN/Tailscale IP if present
            cert_path = Path(os.environ["ALLY_COMPANION_CONFIG_DIR"]) / "tls" / "agent_cert.pem"
            cert_obj = x509.load_pem_x509_certificate(cert_path.read_bytes())
            san_ext = cert_obj.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            san_ips = {str(ip) for ip in san_ext.get_values_for_type(x509.IPAddress)}
            self.assertIn("127.0.0.1", san_ips)
            for ep in pair_data["endpoints"]:
                ep_host = urllib.parse.urlparse(ep).hostname or ""
                if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}", ep_host):
                    self.assertIn(ep_host, san_ips)

            # 2. Redeem the Web Console's QR token against the separate MobileTLSHTTPServer instance!
            parsed_uri = urllib.parse.urlparse(pair_data["uri"])
            qs = urllib.parse.parse_qs(parsed_uri.query)
            qr_tok = qs["tok"][0]
            qr_spki = qs["spki"][0]

            sk = Ed25519PrivateKey.generate()
            pub_b64 = (
                base64.urlsafe_b64encode(sk.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw))
                .rstrip(b"=")
                .decode("ascii")
            )
            tls_ctx = ssl.create_default_context()
            tls_ctx.check_hostname = False
            tls_ctx.verify_mode = ssl.CERT_NONE

            def _mobile_req(method: str, path_q: str, payload: dict[str, Any] | None = None, client_id: str = "") -> tuple[int, dict[str, Any]]:
                raw_b = json.dumps(payload).encode("utf-8") if payload is not None else b""
                hdrs: dict[str, str] = {}
                if payload is not None:
                    hdrs["Content-Type"] = "application/json"
                if client_id:
                    ts_ms = int(time.time() * 1000)
                    nonce = secrets.token_hex(16)
                    sig = sign_canonical_ed25519(
                        sk,
                        method=method,
                        raw_path_and_query=path_q,
                        timestamp_ms=ts_ms,
                        nonce=nonce,
                        body=raw_b,
                    )
                    hdrs.update({
                        "X-Ally-Client-Id": client_id,
                        "X-Ally-Timestamp": str(ts_ms),
                        "X-Ally-Nonce": nonce,
                        "X-Ally-Signature": sig,
                    })
                conn = http.client.HTTPSConnection("127.0.0.1", ext_mobile_state.port, context=tls_ctx, timeout=60)
                try:
                    conn.connect()
                    der = conn.sock.getpeercert(binary_form=True)
                    assert der is not None
                    pem = x509.load_der_x509_certificate(der).public_bytes(Encoding.PEM)
                    self.assertEqual(compute_spki_sha256_b64url(pem), qr_spki)
                    conn.request(method, path_q, body=raw_b, headers=hdrs)
                    r = conn.getresponse()
                    txt = r.read().decode("utf-8")
                    return r.status, (json.loads(txt) if txt else {})
                finally:
                    conn.close()

            st_comp, comp_out = _mobile_req(
                "POST",
                "/api/v1/pair/complete",
                {
                    "pairing_token": qr_tok,
                    "client_name": "Web QR Phone",
                    "platform": "ios",
                    "ed25519_pubkey_b64": pub_b64,
                },
            )
            self.assertEqual(st_comp, 200, comp_out)
            cid = comp_out["client_id"]

            # Authenticated overview succeeds
            st_ov, _ = _mobile_req("GET", "/api/v1/overview", client_id=cid)
            self.assertEqual(st_ov, 200)

            # Web Console GET /api/mobile/devices lists the paired phone
            st_list, list_out = _web_json("GET", "/api/mobile/devices")
            self.assertEqual(st_list, 200)
            self.assertEqual(len(list_out["devices"]), 1)

            # 3. Revoke All Phones via Web Console POST /api/mobile/revoke {"revoke_all": true}
            st_rev_all, rev_all_out = _web_json("POST", "/api/mobile/revoke", {"revoke_all": True})
            self.assertEqual(st_rev_all, 200, rev_all_out)
            self.assertEqual(rev_all_out["revoked_count"], 1)

            # Subsequent signed request to the running MobileTLSHTTPServer MUST immediately fail with 401 AUTH_REVOKED!
            st_after, after_out = _mobile_req("GET", "/api/v1/overview", client_id=cid)
            self.assertEqual(st_after, 401, after_out)
            self.assertEqual(after_out["error"]["code"], "AUTH_REVOKED")
        finally:
            ext_mobile_srv.shutdown()
            ext_mobile_srv.server_close()
            with contextlib.suppress(OSError):
                web_state.stop_mobile_tls_server()
            web_srv.shutdown()
            web_srv.server_close()

    def test_web_console_sd_migrate_format_failure_reports_failed_job_and_http_400_sync(self) -> None:
        web_srv, web_state = create_server(port=0, demo=False)
        web_port = int(web_srv.server_address[1])
        token = web_state.token
        web_thread = threading.Thread(target=web_srv.serve_forever, daemon=True)
        web_thread.start()

        def _web_post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            conn = http.client.HTTPConnection("127.0.0.1", web_port, timeout=60)
            try:
                raw = json.dumps(payload).encode("utf-8")
                conn.request(
                    "POST",
                    path,
                    body=raw,
                    headers={
                        "Host": f"127.0.0.1:{web_port}",
                        "Origin": f"http://127.0.0.1:{web_port}",
                        "X-Ally-Token": token,
                        "Content-Type": "application/json",
                    },
                )
                resp = conn.getresponse()
                return resp.status, json.loads(resp.read().decode("utf-8"))
            finally:
                conn.close()

        def _web_get(path: str) -> tuple[int, dict[str, Any]]:
            conn = http.client.HTTPConnection("127.0.0.1", web_port, timeout=60)
            try:
                conn.request(
                    "GET",
                    path,
                    headers={
                        "Host": f"127.0.0.1:{web_port}",
                        "X-Ally-Token": token,
                    },
                )
                resp = conn.getresponse()
                return resp.status, json.loads(resp.read().decode("utf-8"))
            finally:
                conn.close()

        failed_result = {
            "ok": False,
            "stage_failed": "format_volume",
            "staging_path": r"C:\Users\Player\AllyCompanion_SD_Migration\D_20261222",
            "staging_preserved": True,
            "error": r"Format-Volume failed; verified backup preserved at C:\Users\Player\AllyCompanion_SD_Migration\D_20261222",
        }
        try:
            with mock.patch("ally_companion.web.server.preview_or_migrate_sd_to_ntfs", return_value=failed_result):
                # Synchronous mode returns HTTP 400
                st_sync, out_sync = _web_post(
                    "/api/storage/migrate-sd-ntfs",
                    {
                        "drive_letter": "D",
                        "dry_run": False,
                        "async_job": False,
                        "confirm_token": "FORMAT-D-TO-NTFS",
                    },
                )
                self.assertEqual(st_sync, 400)
                self.assertFalse(out_sync.get("ok", True))

                # Asynchronous mode transitions tracked job to status == "failed" with staging_path in error
                st_async, out_async = _web_post(
                    "/api/storage/migrate-sd-ntfs",
                    {
                        "drive_letter": "D",
                        "dry_run": False,
                        "async_job": True,
                        "confirm_token": "FORMAT-D-TO-NTFS",
                    },
                )
                self.assertEqual(st_async, 200)
                jid = out_async["job"]["job_id"]
                final_job = None
                for _ in range(50):
                    _, jobs_res = _web_get("/api/jobs")
                    rec = next((j for j in jobs_res["jobs"] if j["job_id"] == jid), None)
                    if rec and rec["status"] in ("completed", "failed", "cancelled"):
                        final_job = rec
                        break
                    time.sleep(0.05)
                assert final_job is not None
                self.assertEqual(final_job["status"], "failed")
                self.assertIn("AllyCompanion_SD_Migration", str(final_job.get("error") or ""))
        finally:
            web_srv.shutdown()
            web_srv.server_close()

    def test_robocopy_boundary_exit_codes_late_cancel_commit_and_rollback_failure_injection(self) -> None:
        # 1. restore_rollback_manifest mid-batch os.replace failure restores prior live bytes atomically
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target_dir = root / "Mods" / "Pack"
            target_dir.mkdir(parents=True)
            f1 = target_dir / "a.txt"
            f2 = target_dir / "b.txt"
            f1.write_bytes(b"BACKUP_A")
            f2.write_bytes(b"BACKUP_B")
            manifest = record_rollback_manifest(root / "ModBackups", "test_rb", str(target_dir), [f1, f2])

            f1.write_bytes(b"LIVE_A_BEFORE_RESTORE")
            f2.write_bytes(b"LIVE_B_BEFORE_RESTORE")

            orig_replace = os.replace
            calls = [0]

            def _fail_second_replace(src: str | os.PathLike[str], dst: str | os.PathLike[str]) -> None:
                if ".ally_restore." in str(src):
                    calls[0] += 1
                    if calls[0] == 2:
                        raise OSError("Simulated mid-rollback lock failure")
                orig_replace(src, dst)

            with (
                mock.patch("ally_companion.safety.os.replace", side_effect=_fail_second_replace),
                self.assertRaises(OSError),
            ):
                restore_rollback_manifest(manifest)

            # First file MUST have been rolled back to its pre-restore live state!
            self.assertEqual(f1.read_bytes(), b"LIVE_A_BEFORE_RESTORE")
            self.assertEqual(f2.read_bytes(), b"LIVE_B_BEFORE_RESTORE")

        # 2. Robocopy exit code 7 (copied + extras, success) vs exit code 8 (copy error -> abort & clean dest)
        with tempfile.TemporaryDirectory() as tmp_rc:
            root = Path(tmp_rc)
            steam_c = root / "SteamC"
            sd_lib = root / "SteamD"
            game_c = steam_c / "steamapps" / "common" / "RoboGame"
            game_c.mkdir(parents=True)
            (game_c / "payload.dat").write_bytes(b"ROBO_DATA_12345")
            acf_c = steam_c / "steamapps" / "appmanifest_333333.acf"
            acf_c.write_text(
                '"AppState"\n{\n\t"appid"\t\t"333333"\n\t"name"\t\t"RoboGame"\n'
                '\t"installdir"\t\t"RoboGame"\n\t"SizeOnDisk"\t\t"15"\n}\n',
                encoding="utf-8",
            )
            vdf_p = steam_c / "steamapps" / "libraryfolders.vdf"
            vdf_p.write_text(
                f'"libraryfolders"\n{{\n\t"0"\n\t{{\n\t\t"path"\t\t"{steam_c.as_posix()}"\n'
                '\t\t"apps"\n\t\t{\n\t\t\t"333333"\t\t"15"\n\t\t}\n\t}\n}\n',
                encoding="utf-8",
            )
            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(steam_c),
                steam_libraries=[str(steam_c)],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[
                    {"letter": "C", "root": "C:\\", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3},
                    {"letter": "D", "root": "D:\\", "fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3},
                ],
                backup_root=str(root / "AllyCompanion"),
                user_profile=str(root / "User"),
            )

            class _RoboSimTransport:
                def __init__(self, robo_rc: int, *, set_cancel_after_commit: ProgressReporter | None = None) -> None:
                    self.robo_rc = robo_rc
                    self.late_rep = set_cancel_after_commit

                def probe(self) -> dict:
                    return {"ok": True}

                def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                    if "Get-Process" in script:
                        return CommandResult(0, "explorer", "")
                    return CommandResult(0, json.dumps({"model": "RC72LA", "total_ram_gb": 24}), "")

                def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                    sd_posix = sd_lib.as_posix()
                    mapped = (
                        script.replace("D:\\\\SteamLibrary\\\\", f"{sd_posix}/")
                        .replace("D:\\\\SteamLibrary", sd_posix)
                    )
                    if 'os.name == "nt"' in mapped and "robocopy" in mapped:
                        robo_hook = (
                            "import shutil as _sh, subprocess as _sp\n"
                            f"_ROBO_RC = {self.robo_rc}\n"
                            "_orig_which = _sh.which\n"
                            "_sh.which = lambda n, *a, **k: '/usr/bin/robocopy' if n == 'robocopy' else _orig_which(n, *a, **k)\n"
                            "def _do_robo_fs(args):\n"
                            "    if _ROBO_RC < 8:\n"
                            "        _sh.copytree(args[1], args[2], dirs_exist_ok=True)\n"
                            "    else:\n"
                            "        import os as _o; _o.makedirs(args[2], exist_ok=True)\n"
                            "        open(_o.path.join(args[2], 'partial.tmp'), 'wb').write(b'PART')\n"
                            "def _fake_robo_run(args, **kw):\n"
                            "    if args and args[0] == 'robocopy':\n"
                            "        _do_robo_fs(args)\n"
                            "        return _sp.CompletedProcess(args, _ROBO_RC, '', 'robocopy err' if _ROBO_RC >= 8 else '')\n"
                            "    return _orig_sp_run(args, **kw)\n"
                            "class _FakeRoboPopen:\n"
                            "    def __init__(self, args, **kw):\n"
                            "        _do_robo_fs(args)\n"
                            "        self.returncode = _ROBO_RC\n"
                            "    def poll(self): return self.returncode\n"
                            "    def terminate(self): pass\n"
                            "    def wait(self, timeout=None): return self.returncode\n"
                            "_orig_sp_run = _sp.run\n"
                            "_orig_sp_popen = _sp.Popen\n"
                            "_sp.run = _fake_robo_run\n"
                            "_sp.Popen = lambda args, **kw: _FakeRoboPopen(args, **kw) if (args and args[0] == 'robocopy') else _orig_sp_popen(args, **kw)\n"
                        )
                        mapped = robo_hook + mapped.replace('os.name == "nt"', "True")
                    proc = subprocess.run(
                        [sys.executable, "-X", "utf8", "-u", "-"],
                        input=mapped,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=timeout,
                        check=False,
                    )
                    if self.late_rep is not None and "cancel_flag =" in script:
                        self.late_rep._cancel_event.set()
                    return CommandResult(proc.returncode, proc.stdout, proc.stderr)

            orig_list = ally_companion.features.storage.list_installed_games

            def _force_c(*a: Any, **kw: Any) -> dict:
                inv = orig_list(*a, **kw)
                for g in inv["games"]:
                    g["drive"] = "C"
                return inv

            with (
                mock.patch("ally_companion.features.storage.discover_environment", return_value=fake_env),
                mock.patch("ally_companion.features.storage._validate_target_path_allow_posix", side_effect=lambda p: str(sd_lib) if p == r"D:\SteamLibrary" else p),
                mock.patch("ally_companion.features.storage.list_installed_games", side_effect=_force_c),
            ):
                # Exit code 8 MUST abort, keep source intact, and clean partial destination!
                with self.assertRaisesRegex(SafetyViolationError, "Windows could not copy all files"):
                    preview_or_move_steam_game(_RoboSimTransport(8), appid="333333", dest_drive_letter="D", dry_run=False)
                self.assertTrue((game_c / "payload.dat").is_file())
                self.assertFalse((sd_lib / "steamapps" / "common" / "RoboGame").exists())

                # Exit code 7 + late cancellation AFTER async_move_py already committed MUST complete without deleting destination!
                jm = JobManager()
                cancel_ev = threading.Event()
                rep = ProgressReporter(jm, "late_cancel_move", cancel_ev)
                res_ok = run_steam_move_with_progress(
                    _RoboSimTransport(7, set_cancel_after_commit=rep),
                    appid="333333",
                    dest_drive_letter="D",
                    progress=rep,
                    poll_interval_seconds=0.02,
                )
                self.assertTrue(res_ok["ok"])
                self.assertTrue((sd_lib / "steamapps" / "common" / "RoboGame" / "payload.dat").is_file())

    def test_strict_driver_os_non_interference_and_python310_ast_invariants(self) -> None:
        # 1. wifi_no_power_save NEVER in PRESET_DEFINITIONS or Web/Mobile UI toggles
        self.assertNotIn("wifi_no_power_save", PRESET_DEFINITIONS)
        self.assertEqual(
            set(PRESET_DEFINITIONS.keys()),
            {"hibernate_on_power_button", "disable_fast_startup", "bag_safe_wake_guard"},
        )

        ui_html = render_console_html("safety-token")
        self.assertNotIn("wifi_no_power_save", ui_html)

        # 2. Cache cleaner forbidden markers always protect AMD/DirectX GPU caches and Windows Temp
        for marker in ("\\dxcache", "\\dxccache", "\\d3dscache", "\\windows\\temp", "\\appdata\\"):
            self.assertIn(marker, FORBIDDEN_CACHE_MARKERS)

        # 3. Zero driver/BIOS/VRAM/TDP/Smart App Control/Windows Update driver mutators across src/, setup/, mobile/src/
        forbidden_mutators = (
            "pnputil",
            "ExcludeWUDriversInQualityUpdate",
            "VerifiedAndReputablePolicyState",
            "Set-MpPreference",
            "DisableRealtimeMonitoring",
        )
        scan_files = (
            list((REPO_ROOT / "src").rglob("*.py"))
            + list((REPO_ROOT / "setup").rglob("*.ps1"))
            + list((REPO_ROOT / "mobile" / "src").rglob("*.ts"))
            + list((REPO_ROOT / "mobile" / "src").rglob("*.tsx"))
        )
        self.assertGreater(len(scan_files), 40)
        for fp in scan_files:
            txt = fp.read_text(encoding="utf-8")
            for tok in forbidden_mutators:
                if tok in ("VerifiedAndReputablePolicyState", "DisableRealtimeMonitoring") and fp.name == "snapshot.py":
                    # Read-only winreg.QueryValueEx inspection in snapshot.py is allowed; registry writers are forbidden!
                    self.assertNotIn("SetValueEx", txt)
                    self.assertNotIn("CreateKey", txt)
                    continue
                self.assertNotIn(tok, txt, f"Forbidden OS/driver mutator {tok!r} found in {fp}")

        # 4. Every Python file across src/, scripts/, packaging/, and tests/ parses cleanly and has zero Python 3.10 f-string backslashes
        all_py = (
            list((REPO_ROOT / "src").rglob("*.py"))
            + list((REPO_ROOT / "scripts").rglob("*.py"))
            + list((REPO_ROOT / "packaging").rglob("*.py"))
            + list((REPO_ROOT / "tests").rglob("*.py"))
        )
        for py_file in all_py:
            src = py_file.read_text(encoding="utf-8")
            ast.parse(src, filename=str(py_file))
            violations = _find_fstring_backslash_expressions(src)
            self.assertEqual(
                violations,
                [],
                f"Python 3.10-incompatible backslash inside f-string expression in {py_file}: {violations}",
            )

    def test_stdlib_zero_dependency_startup_without_cryptography_installed(self) -> None:
        # Execute ally_companion.__main__ and web server creation in a clean Python subprocess where
        # importing `cryptography` raises ModuleNotFoundError, proving launchers & handheld provisioned
        # local installs run on stdlib-only Python 3.10+ while `agent` returns actionable install guidance.
        check_script = """
import builtins, io, json, sys, tempfile
from pathlib import Path

orig_import = builtins.__import__
def _block_cryptography(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "cryptography" or name.startswith("cryptography."):
        raise ModuleNotFoundError("No module named 'cryptography'", name="cryptography")
    return orig_import(name, globals, locals, fromlist, level)

builtins.__import__ = _block_cryptography

import ally_companion.__main__ as cli_main
from ally_companion import provisioning
from ally_companion.config import CompanionConfig
from ally_companion.safety import SafetyViolationError
from ally_companion.web.server import create_server

# 1. --help exits 0 cleanly without importing cryptography
try:
    rc_help = cli_main.main(["--help"])
except SystemExit as exc:
    rc_help = int(exc.code or 0)
assert rc_help == 0, f"Expected --help rc 0, got {rc_help}"

# 2. preset --help and devices list work with zero third-party packages
try:
    rc_preset = cli_main.main(["preset", "--help"])
except SystemExit as exc:
    rc_preset = int(exc.code or 0)
assert rc_preset == 0
assert cli_main.main(["devices", "list", "--json"]) in (0, 1)

# 3. Web Console server (used by Launch Ally Companion.cmd / .command & local handheld installs) starts cleanly
srv, state = create_server(
    port=0,
    demo=True,
    cfg=CompanionConfig(mode="local_handheld"),
)
try:
    # Attempting mobile QR pairing without cryptography raises clean SafetyViolationError (HTTP 400), never 500 crash
    raised_clean = False
    try:
        state.get_mobile_pairing_context()
    except SafetyViolationError as exc:
        raised_clean = "a free part that is not on this computer" in str(exc)
    assert raised_clean, "Expected actionable SafetyViolationError when cryptography is missing"
finally:
    srv.server_close()

# 4. Provisioning bundle generation works cleanly on stdlib-only Python
zip_bytes = provisioning.build_clean_handheld_app_zip_bytes()
assert len(zip_bytes) > 10_000

# 5. `ally-companion agent` returns exit code 1 with actionable pip install message
rc_agent = cli_main.main(["agent", "--demo", "--port", "0"])
assert rc_agent == 1, f"Expected agent rc 1 when cryptography is missing, got {rc_agent}"
print("STDLIB_OK")
"""
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(_LOCAL_SRC)
        with tempfile.TemporaryDirectory() as tmp_cfg:
            env["ALLY_COMPANION_CONFIG_DIR"] = tmp_cfg
            proc = subprocess.run(
                [sys.executable, "-c", check_script],
                capture_output=True,
                text=True,
                env=env,
                timeout=90,
                check=False,
            )
        self.assertEqual(proc.returncode, 0, f"STDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("STDLIB_OK", proc.stdout)
        self.assertIn("cryptography>=42.0", proc.stdout + proc.stderr)

    def test_standalone_local_handheld_web_mutations_sync_http400_errors_device_profile_sync_and_readonly_rollback(
        self,
    ) -> None:
        from ally_companion import sync
        from ally_companion.config import CompanionConfig, load_config, save_config

        # 1. Read-only (0o444) mid-batch restore_rollback_manifest recovery
        with tempfile.TemporaryDirectory() as tmp_rb:
            rb_root = Path(tmp_rb)
            live_dir = rb_root / "Mods" / "Pack"
            live_dir.mkdir(parents=True)
            f1 = live_dir / "readonly_first.dat"
            f2 = live_dir / "second.dat"
            f1.write_bytes(b"ORIG_RO_V1")
            f2.write_bytes(b"ORIG_V2")
            os.chmod(f1, 0o444)
            manifest_p = record_rollback_manifest(
                rb_root / "ModBackups" / "rb_ro_1",
                "mod_overwrite",
                str(live_dir),
                [f1, f2],
            )
            os.chmod(f1, 0o644)
            f1.write_bytes(b"LIVE_MODIFIED_1")
            os.chmod(f1, 0o444)
            f2.write_bytes(b"LIVE_MODIFIED_2")

            real_replace = os.replace
            calls = [0]

            def _fail_second_replace(src: Any, dst: Any) -> None:
                calls[0] += 1
                if calls[0] == 2:
                    raise OSError("Simulated lock failure on second os.replace")
                real_replace(src, dst)

            try:
                with (
                    mock.patch("ally_companion.safety.os.replace", side_effect=_fail_second_replace),
                    self.assertRaisesRegex(OSError, "Simulated lock failure"),
                ):
                    restore_rollback_manifest(manifest_p)
                # f1 MUST have been rolled back to LIVE_MODIFIED_1 despite backed-up 0o444 mode!
                self.assertEqual(f1.read_bytes(), b"LIVE_MODIFIED_1")
                self.assertEqual(f2.read_bytes(), b"LIVE_MODIFIED_2")
            finally:
                with contextlib.suppress(OSError):
                    os.chmod(f1, 0o644)

        # 2. Standalone local_handheld Web Console mutations with ALLY_COMPANION_CONFIG_DIR unset
        with tempfile.TemporaryDirectory() as tmp_home:
            hh_home = Path(tmp_home) / "handheld_user"
            pc_cfg_dir = Path(tmp_home) / "pc_cfg"
            hh_home.mkdir(parents=True)
            pc_cfg_dir.mkdir(parents=True)
            hh_dot_dir = hh_home / ".ally-companion"

            prev_cfg_env = os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
            prev_home = os.environ.get("HOME")
            prev_userprof = os.environ.get("USERPROFILE")
            os.environ["HOME"] = str(hh_home)
            os.environ["USERPROFILE"] = str(hh_home)
            try:
                hh_cfg = CompanionConfig(mode="local_handheld", host="")
                save_config(hh_cfg)

                # Initial baseline sync from PC so <handheld>/.ally-companion/sync_state.json already exists
                pc_cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.44", active_device_id="ally-x")

                class _LocalLoopTx:
                    mode_name = "remote_ssh"
                    target_label = "ally-x"

                    def probe(self) -> dict[str, Any]:
                        return {"ok": True}

                    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                        return CommandResult(0, "", "")

                    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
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

                init_sync = sync.sync_bidirectional_state(
                    _LocalLoopTx(),
                    cfg=pc_cfg,
                    config_directory=pc_cfg_dir,
                    remote_config_dir_override=str(hh_dot_dir),
                )
                self.assertTrue(init_sync["ok"])
                self.assertTrue((hh_dot_dir / "sync_state.json").is_file())

                # Now launch Web Console in standalone local_handheld mode (ALLY_COMPANION_CONFIG_DIR unset, cfg.host == "")
                srv_hh, st_hh = create_server(
                    port=0,
                    demo=False,
                    cfg=load_config(),
                )
                t_hh = threading.Thread(target=srv_hh.serve_forever, daemon=True)
                t_hh.start()
                try:
                    def _hh_req(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
                        conn = http.client.HTTPConnection("127.0.0.1", srv_hh.server_port, timeout=60)
                        try:
                            headers = {"X-Ally-Token": st_hh.token}
                            payload = None
                            if body is not None:
                                payload = json.dumps(body).encode("utf-8")
                                headers["Content-Type"] = "application/json"
                            conn.request(method, path, body=payload, headers=headers)
                            resp = conn.getresponse()
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                        finally:
                            conn.close()

                    # POST /api/sync/run MUST be rejected with HTTP 400 in local_handheld mode
                    st_self_sync, err_self_sync = _hh_req("POST", "/api/sync/run", {"mirror_saves": False})
                    self.assertEqual(st_self_sync, 400)
                    self.assertIn("paired PC or Mac", err_self_sync["error"])

                    # Offline handheld mutations via Web Console HTTP endpoints
                    self.assertEqual(_hh_req("POST", "/api/mods/exclude", {"name": "Stardew Valley"})[0], 200)
                    self.assertEqual(_hh_req("POST", "/api/mods/exclude", {"name": "TempGame"})[0], 200)
                    self.assertEqual(_hh_req("POST", "/api/mods/unexclude", {"name": "TempGame"})[0], 200)
                    st_cadd, cadd_out = _hh_req(
                        "POST",
                        "/api/mods/custom-add",
                        {"name": "Handheld Balatro", "install_dir": r"D:\Games\Balatro", "adapter": "lovely"},
                    )
                    self.assertEqual(st_cadd, 200, cadd_out)
                    st_cadd2, _ = _hh_req(
                        "POST",
                        "/api/mods/custom-add",
                        {"name": "Transient Folder", "install_dir": r"D:\Games\Transient", "adapter": "generic"},
                    )
                    self.assertEqual(st_cadd2, 200)
                    self.assertEqual(_hh_req("POST", "/api/mods/custom-remove", {"id_or_name": "Transient Folder"})[0], 200)
                    self.assertEqual(
                        _hh_req("POST", "/api/config", {"xbox_remote_play_client": "greenlight"})[0],
                        200,
                    )
                finally:
                    srv_hh.shutdown()
                    srv_hh.server_close()

                # Verify default load_local_sync_state(cfg=CompanionConfig(mode="local_handheld")) reads root sync_state.json
                loaded_hh_state = sync.load_local_sync_state(cfg=CompanionConfig(mode="local_handheld"))
                self.assertTrue(loaded_hh_state["excluded_games"]["stardew valley"]["excluded"])
                self.assertFalse(loaded_hh_state["excluded_games"]["tempgame"]["excluded"])
                self.assertFalse((hh_dot_dir / "synced" / "local-handheld" / "sync_state.json").exists())

                # Reconnect sync from PC MUST merge handheld edits onto PC rather than wiping handheld config!
                reconnect_sync = sync.sync_bidirectional_state(
                    _LocalLoopTx(),
                    cfg=pc_cfg,
                    config_directory=pc_cfg_dir,
                    remote_config_dir_override=str(hh_dot_dir),
                )
                self.assertTrue(reconnect_sync["ok"])
                self.assertEqual(pc_cfg.excluded_games, ["Stardew Valley"])
                self.assertEqual([t["name"] for t in (pc_cfg.custom_mod_targets or [])], ["Handheld Balatro"])
                self.assertEqual(pc_cfg.xbox_remote_play_client, "greenlight")
            finally:
                if prev_cfg_env is not None:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg_env
                else:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                if prev_home is not None:
                    os.environ["HOME"] = prev_home
                if prev_userprof is not None:
                    os.environ["USERPROFILE"] = prev_userprof
                else:
                    os.environ.pop("USERPROFILE", None)

        # 3. HTTP 400 on ok=False operational endpoints + POST /api/config updating active cfg.devices entry + handheld-app-status
        class _FailingSshTransport:
            mode_name = "remote_ssh"
            target_label = "unreachable"

            def probe(self) -> dict[str, Any]:
                return {"ok": False, "message": "SSH timed out"}

            def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                return CommandResult(255, "", "ssh: connect to host 192.168.1.99 port 22: Operation timed out")

            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                return CommandResult(255, "", "ssh: connect to host 192.168.1.99 port 22: Operation timed out")

        with tempfile.TemporaryDirectory() as tmp_web:
            prev_env = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = tmp_web
            try:
                web_cfg = CompanionConfig()
                web_cfg.upsert_device(
                    device_id="ally-1",
                    name="Primary Ally",
                    mode="remote_ssh",
                    host="192.168.1.10",
                    ssh_user="OldUser",
                    mac_address="aa-bb-cc-dd-ee-ff",
                    activate=True,
                )
                self.assertEqual(len(web_cfg.get_devices()), 1)
                self.assertEqual(web_cfg.get_devices()[0]["mac_address"], "AA:BB:CC:DD:EE:FF")
                save_config(web_cfg)

                srv_fail, st_fail = create_server(
                    port=0,
                    demo=False,
                    cfg=web_cfg,
                    transport_override=_FailingSshTransport(),
                )
                t_fail = threading.Thread(target=srv_fail.serve_forever, daemon=True)
                t_fail.start()
                try:
                    def _wreq(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
                        conn = http.client.HTTPConnection("127.0.0.1", srv_fail.server_port, timeout=60)
                        try:
                            headers = {"X-Ally-Token": st_fail.token}
                            payload = json.dumps(body).encode("utf-8") if body is not None else None
                            if payload is not None:
                                headers["Content-Type"] = "application/json"
                            conn.request(method, path, body=payload, headers=headers)
                            resp = conn.getresponse()
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                        finally:
                            conn.close()

                    # Operational failures MUST return HTTP 400 (never HTTP 200 false-positive clean/synced!)
                    st_cc, cc_body = _wreq("GET", "/api/saves/cloud-check")
                    self.assertEqual(st_cc, 400)
                    self.assertFalse(cc_body["steam_cloud"]["all_synced"])

                    for method, endpoint, req_body in (
                        ("GET", "/api/saves/snapshots", None),
                        ("POST", "/api/saves/backup", {"dry_run": True}),
                        ("POST", "/api/storage/clean-caches", {"dry_run": True}),
                        ("POST", "/api/storage/close-steam", {}),
                        ("GET", "/api/emudeck/audit", None),
                        ("GET", "/api/controller/status", None),
                        ("GET", "/api/setup/handheld-app-status", None),
                    ):
                        code, resp_obj = _wreq(method, endpoint, req_body)
                        self.assertEqual(code, 400, f"Expected HTTP 400 for {method} {endpoint}, got {code}: {resp_obj}")
                        self.assertTrue(bool(resp_obj.get("error")), f"Missing error field on {endpoint}: {resp_obj}")

                    # /api/setup/test-connection intentionally stays HTTP 200 with ok=False for Setup Wizard probe UI
                    st_tc, tc_body = _wreq("POST", "/api/setup/test-connection", {})
                    self.assertEqual(st_tc, 200)
                    self.assertFalse(tc_body["ok"])

                    # POST /api/config updates active device entry in cfg.devices so POST /api/devices/select keeps new host/user
                    st_upd_cfg, upd_cfg_body = _wreq(
                        "POST",
                        "/api/config",
                        {"host": "100.64.0.77", "ssh_user": "NewUser"},
                    )
                    self.assertEqual(st_upd_cfg, 200)
                    self.assertEqual(upd_cfg_body["config"]["devices"][0]["host"], "100.64.0.77")
                    self.assertEqual(upd_cfg_body["config"]["devices"][0]["ssh_user"], "NewUser")
                    self.assertEqual(upd_cfg_body["config"]["devices"][0]["mac_address"], "AA:BB:CC:DD:EE:FF")

                    st_sel, sel_body = _wreq("POST", "/api/devices/select", {"device_id": "ally-1"})
                    self.assertEqual(st_sel, 200)
                    self.assertEqual(sel_body["device"]["host"], "100.64.0.77")
                    self.assertEqual(st_fail.config.host, "100.64.0.77")
                    self.assertEqual(st_fail.config.ssh_user, "NewUser")

                    # Demo mode GET /api/setup/handheld-app-status returns HTTP 200 up_to_date for Overview rendering
                    st_fail.demo_mode = True
                    st_fail.transport_override = None
                    st_hh_demo, hh_demo_body = _wreq("GET", "/api/setup/handheld-app-status")
                    self.assertEqual(st_hh_demo, 200)
                    self.assertTrue(hh_demo_body["installed"])
                    self.assertTrue(hh_demo_body["up_to_date"])
                finally:
                    srv_fail.shutdown()
                    srv_fail.server_close()
            finally:
                if prev_env is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_env
        overview_html = render_console_html("status-tok")
        self.assertIn("/api/setup/handheld-app-status", overview_html)
        self.assertIn("handheldAppStatusRow", overview_html)
        self.assertIn("maybeProvisionLocalAppAndSyncFromWizard", overview_html)
        self.assertNotIn("Ludusavi CLI folder", overview_html)

    # Not Windows' list of installed apps, because the computer that runs this can have Ally Companion.
    @mock.patch.object(provisioning, "_FIND_PROGRAM", provisioning._FIND_PROGRAM.replace("import winreg", "import no_list_here"))
    def test_round3_web_ludusavi_restore_wizard_provisioning_and_live_mod_update_check(self) -> None:
        from ally_companion.config import CompanionConfig, save_config
        from ally_companion.safety import sha256_file

        class _LocalPyWebTransport:
            mode_name = "remote_ssh"
            target_label = "Simulated Web Handheld"

            def __init__(self, extra_env: dict[str, str]) -> None:
                self._extra_env = extra_env

            def probe(self) -> dict[str, Any]:
                return {"ok": True, "mode": self.mode_name, "target": self.target_label, "message": "Connected"}

            def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                return CommandResult(0, "explorer", "")

            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                env = os.environ.copy()
                env.update(self._extra_env)
                env["PYTHONDONTWRITEBYTECODE"] = "1"
                proc = subprocess.run(
                    [sys.executable, "-X", "utf8", "-u", "-"],
                    input=script,
                    capture_output=True,
                    text=True,
                    env=env,
                    timeout=timeout,
                    check=False,
                )
                return CommandResult(proc.returncode, proc.stdout, proc.stderr)

            def upload_file(self, local_path: str | Path, remote_win_path: str, **kwargs: Any) -> dict[str, Any]:
                src = Path(local_path)
                dst = Path(remote_win_path)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}

            def download_file(self, remote_win_path: str, local_path: str | Path, **kwargs: Any) -> dict[str, Any]:
                src = Path(remote_win_path)
                dst = Path(local_path)
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                return {"ok": True, "bytes": dst.stat().st_size, "sha256": sha256_file(dst)}

        with tempfile.TemporaryDirectory() as tmp_r3:
            r3 = Path(tmp_r3)
            cfg_dir = r3 / "pc_cfg"
            hh_home = r3 / "hh_user"
            hh_localappdata = hh_home / "AppData" / "Local"
            bkp_root = r3 / "AllyCompanion"
            saves_dir = bkp_root / "Saves"
            live_save = hh_home / "Saved Games" / "Celeste" / "0.celeste"
            live_save.parent.mkdir(parents=True)
            live_save.write_bytes(b"LIVE_CELESTE_BEFORE")

            (saves_dir / "Celeste").mkdir(parents=True)
            (saves_dir / "Celeste" / "mapping.yaml").write_text("name: Celeste\n", encoding="utf-8")
            (saves_dir / "Celeste" / "0.celeste").write_bytes(b"RESTORED_CELESTE_FROM_LUDUSAVI")

            stardew_dir = r3 / "Steam" / "steamapps" / "common" / "Stardew Valley"
            (stardew_dir / "Mods" / "LookupAnything").mkdir(parents=True)
            (stardew_dir / "Mods" / "LookupAnything" / "manifest.json").write_text(
                json.dumps({
                    "Name": "Lookup Anything",
                    "UniqueID": "Pathoschild.LookupAnything",
                    "Version": "1.44.0",
                }),
                encoding="utf-8",
            )

            fake_bin = r3 / "bin"
            fake_bin.mkdir()
            fake_ludu_py = fake_bin / ("_ludu_web.py" if os.name == "nt" else "ludusavi")
            fake_ludu_py.write_text(
                f"#!{sys.executable}\n"
                "import json, pathlib, sys\n"
                f"dest = pathlib.Path({json.dumps(str(live_save))})\n"
                "payload = b'RESTORED_CELESTE_FROM_LUDUSAVI'\n"
                "if '--preview' in sys.argv:\n"
                "    print(json.dumps({\n"
                "        'overall': {'totalGames': 1, 'totalBytes': len(payload)},\n"
                "        'games': {'Celeste': {'decision': 'Processed', 'files': {str(dest): {'bytes': len(payload)}}}},\n"
                "    }))\n"
                "    sys.exit(0)\n"
                "if '--force' in sys.argv:\n"
                "    dest.write_bytes(payload)\n"
                "    print(json.dumps({'overall': {'totalGames': 1, 'totalBytes': len(payload)}, 'games': {'Celeste': {}}}))\n"
                "    sys.exit(0)\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            if os.name == "nt":
                (fake_bin / "ludusavi.cmd").write_text(
                    f'@"{sys.executable}" "{fake_ludu_py}" %*\r\n',
                    encoding="utf-8",
                )
            else:
                fake_ludu_py.chmod(0o755)

            fake_env = DiscoveredEnvironment(
                username="Player",
                steam_path=str(r3 / "Steam"),
                steam_libraries=[str(r3 / "Steam")],
                xbox_roots=[],
                emulation_roots=[],
                volumes=[{"letter": "D", "root": "D:\\", "fs": "NTFS", "free_bytes": 50 * 1024**3, "total_bytes": 256 * 1024**3}],
                backup_root=str(bkp_root),
                user_profile=str(hh_home),
            )
            tx_web = _LocalPyWebTransport({
                "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}",
                "USERPROFILE": str(hh_home),
                "LOCALAPPDATA": str(hh_localappdata),
            })

            prev_cfg_env = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(cfg_dir)
            try:
                cfg = CompanionConfig(
                    mode="remote_ssh",
                    host="192.168.1.44",
                    ssh_user="Player",
                    data_root=str(bkp_root),
                )
                save_config(cfg)
                srv, st = create_server(port=0, demo=False, cfg=cfg, transport_override=tx_web)
                t_srv = threading.Thread(target=srv.serve_forever, daemon=True)
                t_srv.start()
                try:
                    def _req(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
                        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=60)
                        try:
                            headers = {"X-Ally-Token": st.token}
                            raw = json.dumps(body).encode("utf-8") if body is not None else None
                            if raw is not None:
                                headers["Content-Type"] = "application/json"
                            conn.request(method, path, body=raw, headers=headers)
                            resp = conn.getresponse()
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                        finally:
                            conn.close()

                    with (
                        mock.patch("ally_companion.features.saves.discover_environment", return_value=fake_env),
                        mock.patch("ally_companion.sync.discover_environment", return_value=fake_env),
                    ):
                        # 1. ludusavi_latest reports file_count == 1 and restores cleanly over HTTP (preview + live)
                        st_snaps, snaps_body = _req("GET", "/api/saves/snapshots")
                        self.assertEqual(st_snaps, 200, snaps_body)
                        ludu_snap = next(s for s in snaps_body["snapshots"] if s["snapshot_id"] == "ludusavi_latest")
                        self.assertEqual(ludu_snap["kind"], "ludusavi")
                        self.assertEqual(ludu_snap["file_count"], 1)

                        st_rp, rp_body = _req(
                            "POST",
                            "/api/saves/restore",
                            {"snapshot_id": "ludusavi_latest", "dry_run": True},
                        )
                        self.assertEqual(st_rp, 200, rp_body)
                        self.assertEqual(rp_body["total_files"], 1)
                        self.assertEqual(live_save.read_bytes(), b"LIVE_CELESTE_BEFORE")

                        st_ra, ra_body = _req(
                            "POST",
                            "/api/saves/restore",
                            {"snapshot_id": "ludusavi_latest", "dry_run": False},
                        )
                        self.assertEqual(st_ra, 200, ra_body)
                        self.assertEqual(ra_body["restored_files"], 1)
                        self.assertTrue(ra_body["pre_restore_snapshot_id"].startswith("pre_restore_"))
                        self.assertEqual(live_save.read_bytes(), b"RESTORED_CELESTE_FROM_LUDUSAVI")

                        # 2. Setup Wizard #wizInstallLocalAppChk flow: status -> deploy -> sync
                        st_app0, app0 = _req("GET", "/api/setup/handheld-app-status")
                        self.assertEqual(st_app0, 200, app0)
                        self.assertFalse(app0["installed"])

                        st_dep, dep_body = _req(
                            "POST",
                            "/api/setup/deploy-handheld-app",
                            {"create_shortcuts": False},
                        )
                        self.assertEqual(st_dep, 200, dep_body)
                        self.assertTrue(dep_body["ok"])

                        st_sync, sync_body = _req("POST", "/api/sync/run", {"mirror_saves": False})
                        self.assertEqual(st_sync, 200, sync_body)
                        self.assertTrue(sync_body["ok"])

                        st_app1, app1 = _req("GET", "/api/setup/handheld-app-status")
                        self.assertEqual(st_app1, 200, app1)
                        self.assertTrue(app1["installed"])
                        self.assertTrue(app1["up_to_date"])

                        # 3. Live POST /api/mods/update-check end-to-end through real sources.search_smapi_mods (mocking only urlopen)
                        smapi_http_bodies: list[Any] = []

                        class _FakeSmapiHttpResp:
                            def __init__(self, body_bytes: bytes) -> None:
                                self._body = body_bytes

                            def read(self) -> bytes:
                                return self._body

                            def __enter__(self) -> Any:
                                return self

                            def __exit__(self, *_args: object) -> None:
                                return None

                        def _fake_smapi_urlopen(req: Any, timeout: int = 15) -> _FakeSmapiHttpResp:
                            raw_data = getattr(req, "data", b"") or b"{}"
                            smapi_http_bodies.append(json.loads(raw_data.decode("utf-8")))
                            real_smapi_v3_payload = [
                                {
                                    "id": "Pathoschild.LookupAnything",
                                    "suggestedUpdate": {
                                        "version": "1.46.0",
                                        "url": "https://www.nexusmods.com/stardewvalley/mods/541",
                                    },
                                    "metadata": {
                                        "name": "Lookup Anything",
                                    },
                                }
                            ]
                            return _FakeSmapiHttpResp(json.dumps(real_smapi_v3_payload).encode("utf-8"))

                        def _mock_catalog(*, adapter: str, query: str = "", live: bool = False) -> list[dict[str, Any]]:
                            self.assertTrue(live)
                            return [
                                {
                                    "id": "smapi",
                                    "name": "SMAPI (Stardew Modding API)",
                                    "version": "4.1.10",
                                    "description": "Official Stardew loader",
                                    "download_url": "https://github.com/Pathoschild/SMAPI/releases/tag/4.1.10",
                                }
                            ]

                        with (
                            mock.patch("ally_companion.features.mods.sources.urllib.request.urlopen", side_effect=_fake_smapi_urlopen),
                            mock.patch("ally_companion.web.server.curated_loaders", side_effect=_mock_catalog),
                        ):
                            st_uc, uc_body = _req(
                                "POST",
                                "/api/mods/update-check",
                                {
                                    "game_id": "413150",
                                    "game_name": "Stardew Valley",
                                    "install_dir": str(stardew_dir),
                                    "adapter": "SMAPI",
                                    "live": True,
                                },
                            )
                        self.assertEqual(st_uc, 200, uc_body)
                        self.assertEqual(len(smapi_http_bodies), 1)
                        self.assertEqual(
                            smapi_http_bodies[0],
                            {"mods": [{"id": "Pathoschild.LookupAnything", "installedVersion": "1.44.0"}]},
                        )
                        self.assertEqual(uc_body["installed_count"], 1)
                        self.assertEqual(uc_body["updates_available_count"], 1)
                        self.assertIn("1.46.0", uc_body["summary"])
                        self.assertIn("4.1.10", uc_body["summary"])
                        upd_item = uc_body["installed_updates"][0]
                        self.assertEqual(upd_item["name"], "Lookup Anything")
                        self.assertEqual(upd_item["installed_version"], "1.44.0")
                        self.assertEqual(upd_item["suggested_update_version"], "1.46.0")
                        self.assertEqual(
                            upd_item["suggested_update_url"],
                            "https://www.nexusmods.com/stardewvalley/mods/541",
                        )
                finally:
                    srv.shutdown()
                    srv.server_close()
            finally:
                if prev_cfg_env is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg_env

    def test_round5_cross_surface_web_and_mobile_operation_lock_mutual_exclusion(self) -> None:
        import hashlib
        import zipfile

        from ally_companion.api.server import create_mobile_server
        from ally_companion.config import CompanionConfig
        from ally_companion.web.server import create_server

        try:
            from test_mobile_api import _PinnedMobileClient, _PosixHandheldTransport
        except ModuleNotFoundError:
            if REPO_ROOT not in {Path(p).resolve() for p in sys.path}:
                sys.path.insert(0, str(Path(__file__).resolve().parent))
                from test_mobile_api import _PinnedMobileClient, _PosixHandheldTransport
            else:
                from tests.test_mobile_api import _PinnedMobileClient, _PosixHandheldTransport

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            handheld_root = root / "handheld"
            cfg_dir_tmp = root / "cfg"
            handheld_root.mkdir()
            cfg_dir_tmp.mkdir()

            prev_cfg_env = os.environ.get("ALLY_COMPANION_CONFIG_DIR")
            os.environ["ALLY_COMPANION_CONFIG_DIR"] = str(cfg_dir_tmp)
            try:
                tx = _PosixHandheldTransport(handheld_root)
                shared_cfg = CompanionConfig(mode="local_handheld", data_root=str(tx.backup_root))

                web_srv, web_st = create_server(port=0, demo=False, cfg=shared_cfg, transport_override=tx)
                mob_srv, mob_st = create_mobile_server(
                    port=0,
                    role="handheld",
                    cfg=shared_cfg,
                    tls_dir=cfg_dir_tmp / "tls",
                    devices_path=cfg_dir_tmp / "paired_devices.json",
                    bridge_staging_dir=cfg_dir_tmp / "staging",
                    transport_override=tx,
                    lock_manager=web_st.lock_manager,
                )
                self.assertIs(web_st.lock_manager, mob_st.lock_manager)

                wt = threading.Thread(target=web_srv.serve_forever, daemon=True)
                mt = threading.Thread(target=mob_srv.serve_forever, daemon=True)
                wt.start()
                mt.start()
                try:
                    sess = mob_st.pairing_manager.start_pairing(
                        spki_sha256_b64url=mob_st.tls_identity.spki_sha256_b64url,
                        endpoints=[f"https://127.0.0.1:{mob_st.port}"],
                    )
                    mob_client = _PinnedMobileClient(mob_st.port, mob_st.tls_identity.spki_sha256_b64url)
                    mob_client.pair(sess.pairing_token)

                    def _web_post(path: str, payload: dict | bytes, extra_headers: dict[str, str] | None = None) -> tuple[int, dict]:
                        conn = http.client.HTTPConnection("127.0.0.1", web_st.port, timeout=60)
                        try:
                            headers = {
                                "X-Ally-Token": web_st.token,
                                "Origin": f"http://127.0.0.1:{web_st.port}",
                            }
                            if isinstance(payload, bytes):
                                raw_b = payload
                                headers["Content-Type"] = "application/octet-stream"
                            else:
                                raw_b = json.dumps(payload).encode("utf-8")
                                headers["Content-Type"] = "application/json"
                            if extra_headers:
                                headers.update(extra_headers)
                            conn.request("POST", path, body=raw_b, headers=headers)
                            resp = conn.getresponse()
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                        finally:
                            conn.close()

                    # Pre-stage a mod zip on Web Console to verify 409 does NOT consume staged_p
                    mod_buf = io.BytesIO()
                    with zipfile.ZipFile(mod_buf, "w") as zf:
                        zf.writestr(
                            "TestMod/manifest.json",
                            json.dumps({"Name": "TestMod", "Version": "1.0.0", "UniqueID": "Test.Mod"}),
                        )
                    st_stg, stg_body = _web_post(
                        "/api/mods/stage",
                        mod_buf.getvalue(),
                        {
                            "X-File-Name": "TestMod.zip",
                            "X-Game-Id": "413150",
                            "X-Game-Name": "Stardew Valley",
                            "X-Install-Dir": str(tx.steam_root / "steamapps" / "common" / "Stardew Valley"),
                            "X-Adapter": "smapi",
                        },
                    )
                    self.assertEqual(st_stg, 200, stg_body)
                    stage_id = stg_body["stage_id"]

                    # Pre-stage a mobile chunked upload before locks are held so we can test /complete under Web lock
                    up_bytes = b"hello-cross-surface-lock"
                    up_sha = hashlib.sha256(up_bytes).hexdigest()
                    st_upi, upi_body = mob_client.request_json(
                        "POST",
                        "/api/v1/transfers/uploads",
                        {
                            "root": "inbox",
                            "rel_path": "pre_staged_lock_test.bin",
                            "total_bytes": len(up_bytes),
                            "sha256": up_sha,
                            "overwrite": False,
                        },
                        confirmed=True,
                    )
                    self.assertEqual(st_upi, 200, upi_body)
                    pending_upload_id = upi_body["upload_id"]
                    st_ch, _ = mob_client.put_chunk(pending_upload_id, 0, up_bytes)
                    self.assertEqual(st_ch, 200)

                    # (a) Mobile /api/v1/saves/backup background job holds operation.lock -> Web Console mutations return HTTP 409
                    mob_entered = threading.Event()
                    mob_release = threading.Event()

                    def _blocking_mob_save_backup(*_a: object, **kw: object) -> dict[str, Any]:
                        if not kw.get("dry_run", True):
                            mob_entered.set()
                            mob_release.wait(timeout=30)
                        return {"ok": True, "dry_run": bool(kw.get("dry_run", True)), "engine": "native_folders", "snapshot_id": "Snap1.zip"}

                    with (
                        mock.patch("ally_companion.api.handlers.run_save_backup", side_effect=_blocking_mob_save_backup),
                        mock.patch("ally_companion.features.save_picker.run_save_backup", side_effect=_blocking_mob_save_backup),
                    ):
                        st_mj, mj_body = mob_client.request_json(
                            "POST",
                            "/api/v1/saves/backup",
                            {"dry_run": False},
                            confirmed=True,
                        )
                        self.assertEqual(st_mj, 202, mj_body)
                        self.assertTrue(mob_entered.wait(timeout=30), "Mobile job did not enter lock")

                        try:
                            stardew_inst = str(tx.steam_root / "steamapps" / "common" / "Stardew Valley")
                            web_checks: list[tuple[str, dict | bytes, dict[str, str] | None]] = [
                                ("/api/storage/archive", {"appid": "413150", "archive_drive": "D", "dry_run": False}, None),
                                ("/api/saves/backup", {"dry_run": False}, None),
                                ("/api/saves/restore", {"snapshot_id": "snap_1", "dry_run": False}, None),
                                (
                                    "/api/mods/install-staged",
                                    {
                                        "stage_id": stage_id,
                                        "game_id": "413150",
                                        "game_name": "Stardew Valley",
                                        "install_dir": stardew_inst,
                                        "adapter": "smapi",
                                        "dry_run": False,
                                    },
                                    None,
                                ),
                                (
                                    "/api/mods/toggle",
                                    {
                                        "game_name": "Stardew Valley",
                                        "install_dir": stardew_inst,
                                        "adapter": "smapi",
                                        "mod_name": "TestMod",
                                        "action": "disable",
                                        "dry_run": False,
                                    },
                                    None,
                                ),
                                ("/api/presets/apply", {"preset_id": "hibernate_on_power_button", "dry_run": False}, None),
                                ("/api/storage/clean-caches", {"dry_run": False}, None),
                                (
                                    "/api/transfer/upload",
                                    b"blocked-upload-payload",
                                    {"X-File-Name": "blocked.bin", "X-Root-Id": "inbox"},
                                ),
                            ]
                            for w_path, w_body, w_hdrs in web_checks:
                                w_code, w_resp = _web_post(w_path, w_body, w_hdrs)
                                self.assertEqual(w_code, 409, f"Expected 409 on Web {w_path}, got {w_code}: {w_resp}")
                                self.assertEqual(w_resp.get("operation"), "saves.backup", w_resp)
                                self.assertIn("mobile:", str(w_resp.get("holder") or ""), w_resp)

                            # Verify staged mod was NOT popped/deleted when /api/mods/install-staged returned 409
                            self.assertIsNotNone(web_st.get_staged_mod(stage_id))
                        finally:
                            mob_release.set()

                        deadline = time.time() + 10.0
                        while time.time() < deadline:
                            _, jb = mob_client.request_json("GET", f"/api/v1/jobs/{mj_body['job_id']}")
                            if jb.get("status") in ("completed", "succeeded", "failed", "cancelled"):
                                self.assertIn(jb["status"], ("completed", "succeeded"), jb)
                                break
                            time.sleep(0.05)

                    # (b) Synchronous Web Console mutation holds operation.lock -> Mobile /api/v1/* mutations return 409
                    web_entered = threading.Event()
                    web_release = threading.Event()
                    web_result_holder: list[tuple[int, dict]] = []

                    def _blocking_web_save_backup(*_a: object, **kw: object) -> dict[str, Any]:
                        if not kw.get("dry_run", True):
                            web_entered.set()
                            web_release.wait(timeout=30)
                        return {"ok": True, "dry_run": bool(kw.get("dry_run", True)), "engine": "native"}

                    with mock.patch("ally_companion.web.server.run_save_backup", side_effect=_blocking_web_save_backup):
                        web_worker = threading.Thread(
                            target=lambda: web_result_holder.append(_web_post("/api/saves/backup", {"dry_run": False})),
                            daemon=True,
                        )
                        web_worker.start()
                        self.assertTrue(web_entered.wait(timeout=30), "Web Console synchronous mutation did not enter lock")

                        try:
                            # Power preview reports can_proceed=False and active_lock holder=='desktop_web'
                            st_pp, pp_body = mob_client.request_json(
                                "POST",
                                "/api/v1/power/action",
                                {"action": "hibernate", "dry_run": True},
                            )
                            self.assertEqual(st_pp, 200, pp_body)
                            self.assertIs(pp_body["can_proceed"], False)
                            self.assertEqual(pp_body["active_lock"]["holder"], "desktop_web")

                            # Power execution returns 409 CONFLICT_LOCKED
                            st_pe, pe_body = mob_client.request_json(
                                "POST",
                                "/api/v1/power/action",
                                {"action": "hibernate", "dry_run": False, "confirm_disconnect": True},
                                confirmed=True,
                            )
                            self.assertEqual(st_pe, 409, pe_body)
                            self.assertEqual(pe_body["error"]["code"], "CONFLICT_LOCKED")

                            # Upload init and pre-staged upload complete both return 409 CONFLICT_LOCKED
                            st_ui_blk, ui_blk = mob_client.request_json(
                                "POST",
                                "/api/v1/transfers/uploads",
                                {
                                    "root": "inbox",
                                    "rel_path": "during_lock.bin",
                                    "total_bytes": len(up_bytes),
                                    "sha256": up_sha,
                                    "overwrite": False,
                                },
                                confirmed=True,
                            )
                            self.assertEqual(st_ui_blk, 409, ui_blk)
                            self.assertEqual(ui_blk["error"]["code"], "CONFLICT_LOCKED")

                            st_uc_blk, uc_blk = mob_client.request_json(
                                "POST",
                                f"/api/v1/transfers/uploads/{pending_upload_id}/complete",
                                {},
                            )
                            self.assertEqual(st_uc_blk, 409, uc_blk)
                            self.assertEqual(uc_blk["error"]["code"], "CONFLICT_LOCKED")

                            # Mobile background job submission also returns 409 CONFLICT_LOCKED
                            st_sb_blk, sb_blk = mob_client.request_json(
                                "POST",
                                "/api/v1/saves/backup",
                                {"dry_run": False},
                                confirmed=True,
                            )
                            self.assertEqual(st_sb_blk, 409, sb_blk)
                            self.assertEqual(sb_blk["error"]["code"], "CONFLICT_LOCKED")
                        finally:
                            web_release.set()
                            web_worker.join(timeout=30)

                        self.assertEqual(len(web_result_holder), 1)
                        self.assertEqual(web_result_holder[0][0], 200, web_result_holder[0])

                    # Once Web Console lock releases, pre-staged mobile upload completes cleanly
                    st_uc_ok, uc_ok = mob_client.request_json(
                        "POST",
                        f"/api/v1/transfers/uploads/{pending_upload_id}/complete",
                        {},
                    )
                    self.assertEqual(st_uc_ok, 200, uc_ok)
                finally:
                    web_srv.shutdown()
                    web_srv.server_close()
                    mob_srv.shutdown()
                    mob_srv.server_close()
            finally:
                if prev_cfg_env is None:
                    os.environ.pop("ALLY_COMPANION_CONFIG_DIR", None)
                else:
                    os.environ["ALLY_COMPANION_CONFIG_DIR"] = prev_cfg_env

    def test_progressive_web_ui_wave_c_contracts_and_docs_parity(self) -> None:
        from ally_companion.docs.guide_content import (
            build_public_readme_markdown,
            get_help_reference,
        )
        from ally_companion.features.capabilities import ALLOWED_CAPABILITY_ACTIONS
        from ally_companion.guides import get_help_reference as legacy_get_help_reference

        # 1. DOM, progressive setup containers, Wave C cards/modals & route contract assertions
        html_doc = render_console_html("progressive-wave-c-token")
        self.assertNotIn("onclick=", html_doc.lower())
        self.assertNotIn("wifi_no_power_save", html_doc)

        all_allowed_actions = {
            act for acts in ALLOWED_CAPABILITY_ACTIONS.values() for act in acts
        }
        ui_cap_actions = set(re.findall(r'data-cap-action="([a-z0-9_]+)"', html_doc))
        self.assertGreaterEqual(len(ui_cap_actions), 6)
        for act in ui_cap_actions:
            self.assertIn(act, all_allowed_actions, f"Unknown data-cap-action={act!r} in web/ui.py")
        for cap_id, act_id in re.findall(
            r'executeCapabilitySetup\("([a-z0-9_]+)",\s*"([a-z0-9_]+)"',
            html_doc,
        ):
            self.assertIn(cap_id, ALLOWED_CAPABILITY_ACTIONS)
            self.assertIn(act_id, ALLOWED_CAPABILITY_ACTIONS[cap_id])

        expected_dom_ids = (
            "handheldProfileBadge",
            "profileBadgesRow",
            "travelDialog",
            "rescueDialog",
            "mediaGalleryCard",
            "batteryHealthCard",
            "startupDietCard",
            "nexusOptionalDetails",
            "mobilePairSetupView",
            "tailscaleOptionalCard",
            "visibleTabsListBox",
            "capSetup-saves",
            "capSetup-mods",
            "capSetup-emulation",
            "capSetup-streaming",
        )
        for dom_id in expected_dom_ids:
            self.assertIn(f'id="{dom_id}"', html_doc, f"Missing expected DOM element id={dom_id!r}")

        expected_wave_c_routes = (
            "/api/capabilities/setup",
            "/api/battery",
            "/api/startup",
            "/api/startup/toggle",
            "/api/startup/restore",
            "/api/rescue/processes",
            "/api/rescue/close",
            "/api/media",
            "/api/media/thumbnail",
            "/api/media/previews",
            "/api/media/export",
            "/api/travel",
            "/api/power/action",
            "/api/mods/nexus-lookup",
        )
        for api_route in expected_wave_c_routes:
            self.assertIn(api_route, html_doc, f"Expected Web Console UI to wire {api_route}")

        # 2. Live loopback HTTP round-trips across progressive setup & Wave C endpoints
        web_srv, web_st = create_server(port=0, demo=True)
        web_port = int(web_srv.server_address[1])
        tok = web_st.token
        wt = threading.Thread(target=web_srv.serve_forever, daemon=True)
        wt.start()

        def _json_req(
            method: str,
            path: str,
            payload: dict[str, Any] | None = None,
            *,
            with_token: bool = True,
        ) -> tuple[int, bytes, dict[str, str]]:
            conn = http.client.HTTPConnection("127.0.0.1", web_port, timeout=60)
            try:
                raw = json.dumps(payload).encode("utf-8") if payload is not None else b""
                hdrs: dict[str, str] = {
                    "Host": f"127.0.0.1:{web_port}",
                    "Origin": f"http://127.0.0.1:{web_port}",
                }
                if with_token:
                    hdrs["X-Ally-Token"] = tok
                if payload is not None:
                    hdrs["Content-Type"] = "application/json"
                conn.request(method, path, body=raw, headers=hdrs)
                resp = conn.getresponse()
                body_bytes = resp.read()
                resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
                return resp.status, body_bytes, resp_hdrs
            finally:
                conn.close()

        try:
            # Overview includes handheld_profile and capabilities with phone_companion off by default
            st_ov, raw_ov, _ = _json_req("GET", "/api/overview")
            self.assertEqual(st_ov, 200)
            ov = json.loads(raw_ov.decode("utf-8"))
            self.assertIn("ROG Ally X", ov["handheld_profile"]["display_name"])
            caps = ov["capabilities"]["capabilities"]
            for cap_key in (
                "saves",
                "playtime",
                "mods",
                "emulation",
                "streaming",
                "phone_companion",
                "remote_tailscale",
            ):
                self.assertIn(cap_key, caps)
            self.assertEqual(caps["phone_companion"]["state"], "needs_setup")

            # Progressive tab hide -> hidden, show -> restored; phone enable -> ready -> disable -> needs_setup
            st_hide, raw_hide, _ = _json_req(
                "POST",
                "/api/capabilities/setup",
                {"capability_id": "emulation", "action_id": "hide_capability"},
            )
            self.assertEqual(st_hide, 200)
            self.assertEqual(
                json.loads(raw_hide.decode("utf-8"))["updated_capability"]["state"],
                "hidden",
            )

            st_show, raw_show, _ = _json_req(
                "POST",
                "/api/capabilities/setup",
                {"capability_id": "emulation", "action_id": "show_capability"},
            )
            self.assertEqual(st_show, 200)
            self.assertNotEqual(
                json.loads(raw_show.decode("utf-8"))["updated_capability"]["state"],
                "hidden",
            )

            st_ph_on, raw_ph_on, _ = _json_req(
                "POST",
                "/api/capabilities/setup",
                {"capability_id": "phone_companion", "action_id": "enable_phone_companion"},
            )
            self.assertEqual(st_ph_on, 200)
            self.assertEqual(
                json.loads(raw_ph_on.decode("utf-8"))["updated_capability"]["state"],
                "ready",
            )

            st_ph_off, raw_ph_off, _ = _json_req(
                "POST",
                "/api/capabilities/setup",
                {"capability_id": "phone_companion", "action_id": "disable_phone_companion"},
            )
            self.assertEqual(st_ph_off, 200)
            self.assertEqual(
                json.loads(raw_ph_off.decode("utf-8"))["updated_capability"]["state"],
                "needs_setup",
            )

            # Travel readiness 6-point check
            st_tr, raw_tr, _ = _json_req("GET", "/api/travel")
            self.assertEqual(st_tr, 200)
            tr = json.loads(raw_tr.decode("utf-8"))
            self.assertTrue(tr["ok"])
            self.assertEqual(len(tr["checks"]), 6)

            # Rescue processes & close (+ protected process blocklist HTTP 400)
            st_rp, raw_rp, _ = _json_req("GET", "/api/rescue/processes")
            self.assertEqual(st_rp, 200)
            rp = json.loads(raw_rp.decode("utf-8"))
            self.assertGreaterEqual(len(rp["processes"]), 1)
            first_proc = rp["processes"][0]
            st_rc, raw_rc, _ = _json_req(
                "POST",
                "/api/rescue/close",
                {
                    "pid": first_proc["pid"],
                    "process_name": first_proc["process_name"],
                    "force": False,
                },
            )
            self.assertEqual(st_rc, 200)
            self.assertTrue(json.loads(raw_rc.decode("utf-8"))["ok"])

            st_rc_prot, _, _ = _json_req(
                "POST",
                "/api/rescue/close",
                {"pid": 2200, "process_name": "sshd.exe", "force": True},
            )
            self.assertEqual(st_rc_prot, 400)

            # Media Hub list, token-gated thumbnail, and local export
            st_md, raw_md, _ = _json_req("GET", "/api/media?source=all")
            self.assertEqual(st_md, 200)
            md = json.loads(raw_md.decode("utf-8"))
            self.assertGreaterEqual(len(md["items"]), 1)
            item_id = urllib.parse.quote(md["items"][0]["media_id"], safe="")

            st_th_unauth, _, _ = _json_req(
                "GET",
                f"/api/media/thumbnail?id={item_id}",
                with_token=False,
            )
            self.assertEqual(st_th_unauth, 401)

            st_th, raw_th, hdr_th = _json_req("GET", f"/api/media/thumbnail?id={item_id}")
            self.assertEqual(st_th, 200)
            self.assertTrue(hdr_th.get("content-type", "").startswith("image/"))
            self.assertGreater(len(raw_th), 20)

            st_me, raw_me, _ = _json_req("POST", "/api/media/export", {"limit": 5})
            self.assertEqual(st_me, 200)
            self.assertTrue(json.loads(raw_me.decode("utf-8"))["ok"])

            # Battery Health & Startup Apps Diet (+ protected startup HTTP 400)
            st_bat, raw_bat, _ = _json_req("GET", "/api/battery")
            self.assertEqual(st_bat, 200)
            self.assertTrue(json.loads(raw_bat.decode("utf-8"))["ok"])

            st_su, raw_su, _ = _json_req("GET", "/api/startup")
            self.assertEqual(st_su, 200)
            su = json.loads(raw_su.decode("utf-8"))
            self.assertGreaterEqual(len(su["apps"]), 1)
            tog_item = next(it for it in su["apps"] if not it.get("protected"))
            st_tog, raw_tog, _ = _json_req(
                "POST",
                "/api/startup/toggle",
                {"name": tog_item["name"], "enabled": False},
            )
            self.assertEqual(st_tog, 200)
            self.assertTrue(json.loads(raw_tog.decode("utf-8"))["ok"])

            st_tog_prot, _, _ = _json_req(
                "POST",
                "/api/startup/toggle",
                {"name": "ArmouryCrateSE", "enabled": False},
            )
            self.assertEqual(st_tog_prot, 400)

            st_res, raw_res, _ = _json_req("POST", "/api/startup/restore", {})
            self.assertEqual(st_res, 200)
            self.assertTrue(json.loads(raw_res.decode("utf-8"))["ok"])

            # Power action preview + confirm_disconnect guard + execute
            st_pw_prev, raw_pw_prev, _ = _json_req(
                "POST",
                "/api/power/action",
                {"action": "hibernate", "dry_run": True},
            )
            self.assertEqual(st_pw_prev, 200)
            self.assertTrue(json.loads(raw_pw_prev.decode("utf-8"))["can_proceed"])

            st_pw_guard, _, _ = _json_req(
                "POST",
                "/api/power/action",
                {"action": "hibernate", "dry_run": False, "confirm_disconnect": False},
            )
            self.assertEqual(st_pw_guard, 400)

            st_pw_exec, raw_pw_exec, _ = _json_req(
                "POST",
                "/api/power/action",
                {"action": "hibernate", "dry_run": False, "confirm_disconnect": True},
            )
            self.assertEqual(st_pw_exec, 200)
            self.assertTrue(json.loads(raw_pw_exec.decode("utf-8"))["dispatched"])

            # Optional Nexus Mods metadata lookup (unconfigured 400 -> save key -> URL lookup 200 -> invalid URL 400 -> clear key)
            st_nx_nokey, _, _ = _json_req(
                "GET",
                "/api/mods/nexus-lookup?url=https%3A%2F%2Fwww.nexusmods.com%2Fstardewvalley%2Fmods%2F2400",
            )
            self.assertEqual(st_nx_nokey, 400)

            st_nx_save, _, _ = _json_req(
                "POST",
                "/api/config",
                {"nexus_api_key": "demo_personal_nexus_key_12345"},
            )
            self.assertEqual(st_nx_save, 200)

            st_nx_url, raw_nx_url, _ = _json_req(
                "GET",
                "/api/mods/nexus-lookup?url=https%3A%2F%2Fwww.nexusmods.com%2Fstardewvalley%2Fmods%2F2400",
            )
            self.assertEqual(st_nx_url, 200)
            nx_obj = json.loads(raw_nx_url.decode("utf-8"))
            self.assertEqual(nx_obj["mod"]["domain"], "stardewvalley")
            self.assertEqual(nx_obj["mod"]["mod_id"], 2400)

            st_nx_bad, _, _ = _json_req(
                "GET",
                "/api/mods/nexus-lookup?url=https%3A%2F%2Fexample.com%2Fnot-nexus",
            )
            self.assertEqual(st_nx_bad, 400)

            st_nx_spoof, _, _ = _json_req(
                "GET",
                "/api/mods/nexus-lookup?url=https%3A%2F%2Fevil-nexusmods.com%2Fstardewvalley%2Fmods%2F2400",
            )
            self.assertEqual(st_nx_spoof, 400)

            st_nx_noscheme, raw_nx_noscheme, _ = _json_req(
                "GET",
                "/api/mods/nexus-lookup?url=www.nexusmods.com%2Fstardewvalley%2Fmods%2F2400",
            )
            self.assertEqual(st_nx_noscheme, 200)
            self.assertEqual(
                json.loads(raw_nx_noscheme.decode("utf-8"))["mod"]["mod_id"],
                2400,
            )

            st_nx_clr, raw_nx_clr, _ = _json_req(
                "POST",
                "/api/config",
                {"clear_nexus_key": True},
            )
            self.assertEqual(st_nx_clr, 200)
            self.assertFalse(
                json.loads(raw_nx_clr.decode("utf-8"))["config"]["nexus_api_key_configured"]
            )
        finally:
            web_srv.shutdown()
            web_srv.server_close()

        # 3. Single-source docs parity & Web Console inline script syntax check
        help_sections = get_help_reference()
        self.assertEqual(help_sections, legacy_get_help_reference())
        self.assertGreaterEqual(len(help_sections), 7)
        self.assertEqual(
            (REPO_ROOT / "README.md").read_text(encoding="utf-8"),
            build_public_readme_markdown(),
        )

        rendered_html = render_console_html("test_session_tok")
        self.assertIn(r'|| "D:\\Emulation"', rendered_html)
        node_bin = shutil.which("node") or (
            "/opt/anaconda3/bin/node" if Path("/opt/anaconda3/bin/node").is_file() else ""
        )
        if node_bin:
            with tempfile.TemporaryDirectory() as tmp_js:
                script_matches = re.findall(
                    r"<script[^>]*>(.*?)</script>", rendered_html, flags=re.DOTALL
                )
                self.assertGreaterEqual(len(script_matches), 1)
                js_path = Path(tmp_js) / "console_inline.js"
                js_path.write_text("\n;\n".join(script_matches), encoding="utf-8")
                node_chk = subprocess.run(
                    [node_bin, "--check", str(js_path)],
                    capture_output=True,
                    text=True,
                    timeout=90,
                    check=False,
                )
                self.assertEqual(node_chk.returncode, 0, node_chk.stderr or node_chk.stdout)

    def test_web_console_runtime_js_vm_executes_fmt_local_time_and_five_renderers(self) -> None:
        node_bin = _resolve_node_binary()
        web_srv, web_st = create_server(port=0, demo=True)
        web_port = int(web_srv.server_address[1])
        tok = web_st.token
        wt = threading.Thread(target=web_srv.serve_forever, daemon=True)
        wt.start()

        try:
            rendered_html = render_console_html(tok)
            inline_scripts = _extract_inline_scripts(rendered_html)
            self.assertGreaterEqual(len(inline_scripts), 1)

            with tempfile.TemporaryDirectory() as tmp_vm:
                console_js_path = Path(tmp_vm) / "console_runtime.js"
                console_js_path.write_text("\n;\n".join(inline_scripts), encoding="utf-8")

                harness_js_path = Path(tmp_vm) / "run_console_vm.js"
                harness_js = r"""
const fs = require("node:fs");
const vm = require("node:vm");

const [jsPath, baseUrl] = process.argv.slice(2);
const code = fs.readFileSync(jsPath, "utf8");

const elements = new Map();
function makeClassList(el) {
  const classes = new Set();
  const sync = () => { el.className = Array.from(classes).join(" "); };
  return {
    add: (...names) => { names.forEach((n) => { if (n) classes.add(n); }); sync(); },
    remove: (...names) => { names.forEach((n) => classes.delete(n)); sync(); },
    toggle: (name, force) => {
      const shouldHave = force === undefined ? !classes.has(name) : Boolean(force);
      if (shouldHave) classes.add(name); else classes.delete(name);
      sync();
      return shouldHave;
    },
    contains: (name) => classes.has(name),
  };
}

function makeElement(id = "") {
  const el = {
    id,
    tagName: "DIV",
    value: "",
    checked: false,
    disabled: false,
    hidden: false,
    open: false,
    returnValue: "",
    className: "",
    textContent: "",
    _innerHTML: "",
    style: {},
    dataset: {},
    files: [],
    options: [],
    children: [],
    addEventListener: () => {},
    removeEventListener: () => {},
    querySelector: (sel) => getEl("el_qs:" + id + ":" + String(sel)),
    querySelectorAll: () => [],
    closest: () => null,
    setAttribute: function (k, v) { this[k] = String(v); },
    getAttribute: function (k) { return this[k] ?? null; },
    removeAttribute: function (k) { delete this[k]; },
    appendChild: function (child) { this.children.push(child); return child; },
    replaceChildren: function (...kids) { this.children = [...kids]; },
    showModal: function () { this.open = true; },
    close: function () { this.open = false; },
    focus: () => {},
    click: () => {},
    scrollIntoView: () => {},
    getBoundingClientRect: () => ({ left: 0, top: 0, right: 400, bottom: 300, width: 400, height: 300 }),
  };
  Object.defineProperty(el, "innerHTML", {
    get() { return this._innerHTML; },
    set(val) { this._innerHTML = String(val ?? ""); },
  });
  el.classList = makeClassList(el);
  return el;
}

function getEl(id) {
  if (!elements.has(id)) {
    elements.set(id, makeElement(id));
  }
  return elements.get(id);
}

const storageMap = new Map();
const localStorageStub = {
  getItem: (k) => (storageMap.has(k) ? storageMap.get(k) : null),
  setItem: (k, v) => { storageMap.set(String(k), String(v)); },
  removeItem: (k) => { storageMap.delete(String(k)); },
};

const mediaFilterButtons = ["all", "steam", "windows_screenshots", "game_bar"].map((src) => {
  const btn = makeElement("media_pill_" + src);
  btn.tagName = "BUTTON";
  btn.dataset.mediaSource = src;
  btn.setAttribute("data-media-source", src);
  btn.setAttribute("aria-pressed", src === "all" ? "true" : "false");
  return btn;
});

const documentStub = {
  body: makeElement("body"),
  documentElement: makeElement("html"),
  activeElement: null,
  getElementById: (id) => getEl(String(id)),
  createElement: (tag) => { const e = makeElement(""); e.tagName = String(tag || "DIV").toUpperCase(); return e; },
  querySelector: (sel) => getEl("doc_qs:" + String(sel)),
  querySelectorAll: (sel) => (String(sel) === "#mediaSourcePills button[data-media-source]" ? mediaFilterButtons : []),
  addEventListener: () => {},
};

async function vmFetch(input, init = {}) {
  const rawPath = String(input);
  if (rawPath === "/api/mods/backups") {
    return {
      ok: true,
      status: 200,
      text: async () => JSON.stringify({
        ok: true,
        backups: [
          {
            backup_id: "mod_rb_20261222",
            mod_name: "CJBCheatsMenu",
            action: "install",
            created_at: "2026-12-22T14:05:00Z",
            file_count: 3,
          },
        ],
      }),
    };
  }
  const url = rawPath.startsWith("http") ? rawPath : (baseUrl + rawPath);
  const headers = { ...(init.headers || {}), Origin: baseUrl };
  return globalThis.fetch(url, { ...init, headers });
}

const timers = new Set();
const sandbox = {
  console,
  window: null,
  addEventListener: () => {},
  document: documentStub,
  localStorage: localStorageStub,
  location: { origin: baseUrl, href: baseUrl + "/", reload: () => {} },
  navigator: { clipboard: { writeText: async () => {} }, getGamepads: () => [] },
  fetch: vmFetch,
  URL,
  URLSearchParams,
  Blob,
  FormData,
  ArrayBuffer,
  Uint8Array,
  Date,
  Intl,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  Map,
  Set,
  RegExp,
  JSON,
  Error,
  TypeError,
  Promise,
  encodeURIComponent,
  decodeURIComponent,
  unescape,
  btoa: (s) => Buffer.from(String(s), "binary").toString("base64"),
  atob: (s) => Buffer.from(String(s), "base64").toString("binary"),
  requestAnimationFrame: () => 1,
  cancelAnimationFrame: () => {},
  setTimeout: (fn, ms) => { const t = setTimeout(fn, ms); timers.add(t); return t; },
  clearTimeout: (t) => { timers.delete(t); clearTimeout(t); },
  setInterval: (fn, ms) => { const t = setInterval(fn, ms); timers.add(t); return t; },
  clearInterval: (t) => { timers.delete(t); clearInterval(t); },
};
sandbox.window = sandbox;
sandbox.globalThis = sandbox;

(async () => {
  vm.createContext(sandbox);
  vm.runInContext(code, sandbox, { filename: "console_runtime.js" });

  await vm.runInContext(`(async () => {
    await refreshAll(false);
    const sampleTs = fmtLocalTime("2026-12-22T14:00:00Z");
    await loadTravelReadiness();
    await loadMediaGallery();
    await loadSnapshots();
    await loadModProfilesAndRollbacks();
    renderMobilePairedDevices([
      {
        client_id: "phone_01",
        client_name: "Test Phone",
        platform: "ios",
        paired_at: "2026-12-22T14:10:00Z",
      },
    ]);
    stopMobileQrCountdown();

    const beforeSwitchSnap = {
      travelBadge: document.getElementById("travelScoreBadge").textContent,
      travelCheckedAt: document.getElementById("travelCheckedAtLabel").textContent,
      travelHtml: document.getElementById("travelChecksContainer").innerHTML,
      mediaCount: document.getElementById("mediaCountLabel").textContent,
      mediaHtml: document.getElementById("mediaGalleryGrid").innerHTML,
      snapshotsHtml: document.getElementById("snapshotsBody").innerHTML,
      modRollbacksHtml: document.getElementById("modRollbacksBox").innerHTML,
      pairedPhonesHtml: document.getElementById("mobilePairedDevicesBox").innerHTML,
    };

    // Simulate switching from Preview Mode (with populated sub-tab caches and demo-only mod game) to Device B
    document.getElementById("tab-safety").hidden = true;
    healthTabLoadedOnce = true;
    document.getElementById("batteryHealthBox").innerHTML = "<div>Device A 80 Wh battery report</div>";
    document.getElementById("bagSafetyPill").textContent = "Bag-Safe Protected";
    document.getElementById("bagSafetyPill").className = "pill ok";
    document.getElementById("startupAppsBox").innerHTML = "<label>Device A Epic Launcher</label>";
    document.getElementById("restoreStartupBtn").disabled = false;
    activeMediaSource = "steam";
    document.querySelectorAll("#mediaSourcePills button[data-media-source]").forEach((b) => {
      b.setAttribute("aria-pressed", b.dataset.mediaSource === "steam" ? "true" : "false");
    });
    thumbDataUrlCache.set("med_demo_1", "data:image/png;base64,AAAA");
    selectedModGameId = "999999_only_on_device_a";
    renderState({
      mode: "remote_ssh",
      connection: { ok: true, mode: "remote_ssh", target: "192.168.1.90" },
      config: { mode: "remote_ssh", active_device_id: "device-b", host: "192.168.1.90", devices: [] },
      hardware: { model: "ROG Ally X" },
      environment: { volumes: [] },
      system: {},
      games: [{ id: "413150", name: "Stardew Valley", store: "steam", adapter: "smapi" }],
      excluded: [],
      presets: {},
      presets_current: {},
      capabilities: stateCache ? stateCache.capabilities : { capabilities: {} },
    });

    const pillStates = {};
    document.querySelectorAll("#mediaSourcePills button[data-media-source]").forEach((b) => {
      pillStates[b.dataset.mediaSource] = b.getAttribute("aria-pressed");
    });

    // Hidden optional tab shortcut shows guidance banner instead of silently failing
    document.getElementById("tabbtn-saves").hidden = true;
    document.getElementById("tabbtn-saves").textContent = "Saves";
    switchTab("saves");
    const hiddenTabBanner = document.getElementById("statusBanner").innerHTML;
    document.getElementById("tabbtn-saves").hidden = false;
    showBanner("");

    globalThis.__vmResults = {
      sampleTs,
      ...beforeSwitchSnap,
      afterSwitchHealthLoaded: healthTabLoadedOnce,
      afterSwitchMediaCacheLen: mediaItemsCache.length,
      afterSwitchThumbCacheSize: thumbDataUrlCache.size,
      afterSwitchSelectedModGameId: selectedModGameId,
      afterSwitchBatteryHtml: document.getElementById("batteryHealthBox").innerHTML,
      afterSwitchBagPillText: document.getElementById("bagSafetyPill").textContent,
      afterSwitchBagPillClass: document.getElementById("bagSafetyPill").className,
      afterSwitchStartupHtml: document.getElementById("startupAppsBox").innerHTML,
      afterSwitchRestoreStartupDisabled: document.getElementById("restoreStartupBtn").disabled,
      afterSwitchMediaCountLabel: document.getElementById("mediaCountLabel").textContent,
      afterSwitchPillStates: pillStates,
      hiddenTabBanner,
      bannerError: document.getElementById("statusBanner").classList.contains("error"),
      bannerText: document.getElementById("statusBanner").textContent,
    };
  })()`, sandbox);

  for (const t of timers) {
    clearInterval(t);
    clearTimeout(t);
  }
  process.stdout.write(JSON.stringify(sandbox.__vmResults));
})().catch((err) => {
  for (const t of timers) {
    clearInterval(t);
    clearTimeout(t);
  }
  process.stderr.write(String(err && err.stack ? err.stack : err) + "\n");
  process.exit(1);
});
"""
                harness_js_path.write_text(harness_js, encoding="utf-8")

                vm_run = subprocess.run(
                    [node_bin, str(harness_js_path), str(console_js_path), f"http://127.0.0.1:{web_port}"],
                    capture_output=True,
                    text=True,
                    timeout=30,
                    check=False,
                )
                self.assertEqual(
                    vm_run.returncode,
                    0,
                    f"Web Console JS VM execution failed:\n{vm_run.stderr or vm_run.stdout}",
                )
                vm_out = json.loads(vm_run.stdout)
                self.assertIn("2026", vm_out["sampleTs"])
                self.assertNotEqual(vm_out["sampleTs"], "2026-12-22T14:00:00Z")
                self.assertFalse(vm_out["bannerError"], vm_out["bannerText"])
                self.assertIn("6/6", vm_out["travelBadge"])
                self.assertIn("Ready for Travel", vm_out["travelBadge"])
                self.assertTrue(vm_out["travelCheckedAt"].startswith("Checked "))
                self.assertIn("travel-check-row", vm_out["travelHtml"])
                self.assertIn("media-tile", vm_out["mediaHtml"])
                self.assertIn(">Restore<", vm_out["snapshotsHtml"])
                self.assertIn("CJBCheatsMenu", vm_out["modRollbacksHtml"])
                self.assertIn("Undo", vm_out["modRollbacksHtml"])
                self.assertIn("Test Phone", vm_out["pairedPhonesHtml"])
                self.assertIn("Paired:", vm_out["pairedPhonesHtml"])
                self.assertFalse(vm_out["afterSwitchHealthLoaded"])
                self.assertEqual(vm_out["afterSwitchMediaCacheLen"], 0)
                self.assertEqual(vm_out["afterSwitchThumbCacheSize"], 0)
                self.assertEqual(vm_out["afterSwitchSelectedModGameId"], "413150")
                self.assertNotIn("Device A", vm_out["afterSwitchBatteryHtml"])
                self.assertIn("Choose Check Battery", vm_out["afterSwitchBatteryHtml"])
                self.assertEqual(vm_out["afterSwitchBagPillText"], "Inspecting...")
                self.assertEqual(vm_out["afterSwitchBagPillClass"], "pill")
                self.assertEqual(
                    vm_out["afterSwitchStartupHtml"],
                    "Choose Refresh to see them.",
                )
                self.assertTrue(vm_out["afterSwitchRestoreStartupDisabled"])
                self.assertEqual(
                    vm_out["afterSwitchMediaCountLabel"],
                    "Not loaded yet.",
                )
                self.assertEqual(
                    vm_out["afterSwitchPillStates"],
                    {
                        "all": "true",
                        "steam": "false",
                        "windows_screenshots": "false",
                        "game_bar": "false",
                    },
                )
                self.assertIn("Tabs &amp; Features", vm_out["hiddenTabBanner"])

                from ally_companion.guides.mod_walkthroughs import get_mod_guides

                bg3_guide = next(g for g in get_mod_guides() if g["id"] == "baldurs_gate_3")
                self.assertNotIn("atomic", bg3_guide.get("template_html", "").lower())
                self.assertIn("Profiles &amp; Undo", bg3_guide.get("template_html", ""))
        finally:
            web_srv.shutdown()
            web_srv.server_close()

    def test_offline_cached_snapshot_recomputes_live_capabilities_and_blocks_disabled_pair_start(self) -> None:
        from ally_companion.config import CompanionConfig

        class _AwakeThenAsleepTransport:
            mode_name = "remote_ssh"
            target_label = "192.168.1.88"

            def __init__(self) -> None:
                self.online = True

            def probe(self) -> dict[str, Any]:
                if self.online:
                    return {"ok": True, "mode": "remote_ssh", "target": self.target_label}
                return {
                    "ok": False,
                    "mode": "remote_ssh",
                    "target": self.target_label,
                    "message": "Handheld is asleep in Hibernate.",
                }

            def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
                _ = (script, timeout)
                if not self.online:
                    raise AssertionError("Asleep transport must not execute PowerShell.")
                return CommandResult(0, "{}", "")

            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                _ = (script, timeout)
                if not self.online:
                    raise AssertionError("Asleep transport must not execute remote Python.")
                return CommandResult(
                    0,
                    json.dumps(
                        {
                            "hardware": {
                                "manufacturer": "ASUSTeK COMPUTER INC.",
                                "model": "ROG Ally X RC72LA_RC72LA",
                                "system_family": "ROG Ally",
                                "baseboard_product": "RC72LA",
                                "total_ram_gb": 24.0,
                                "os_caption": "Windows 11 Home",
                                "os_build": "26200",
                            },
                            "environment": {
                                "username": "Player",
                                "user_profile": r"C:\Users\Player",
                                "backup_root": r"D:\AllyCompanion",
                                "steam_path": r"C:\Program Files (x86)\Steam",
                                "steam_libraries": [r"C:\Program Files (x86)\Steam"],
                                "emulation_roots": [],
                                "volumes": [
                                    {
                                        "letter": "C",
                                        "root": "C:\\",
                                        "fs": "NTFS",
                                        "free_bytes": 200 * 1024**3,
                                        "total_bytes": 1024 * 1024**3,
                                    }
                                ],
                            },
                            "system": {
                                "bios_version": "RC72LA.313",
                                "gpu_name": "AMD Radeon Graphics",
                            },
                            "presets_current": {
                                "is_admin": True,
                                "fast_startup_enabled": False,
                                "all_schemes_hibernate": True,
                                "bag_safe_wake_guard_enabled": True,
                                "has_backup": True,
                            },
                            "games": [
                                {
                                    "appid": "413150",
                                    "name": "Stardew Valley",
                                    "store": "steam",
                                    "install_dir": r"C:\Program Files (x86)\Steam\steamapps\common\Stardew Valley",
                                    "drive": "C",
                                    "size_bytes": 650 * 1024**2,
                                }
                            ],
                            "streaming_detected": {"moonlight": True},
                            "capabilities_probe": {
                                "ludusavi_installed": True,
                                "save_vault_exists": True,
                                "emudeck_installed": False,
                            },
                        }
                    ),
                    "",
                )

        sim_tx = _AwakeThenAsleepTransport()
        cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.88", ssh_user="Player")
        web_srv, web_st = create_server(port=0, demo=False, cfg=cfg)
        web_st.transport_override = sim_tx
        web_st.make_transport = lambda: sim_tx  # type: ignore[method-assign]
        web_st.mobile_bind_host = "127.0.0.1"
        web_st.mobile_port = 0
        web_port = int(web_srv.server_address[1])
        tok = web_st.token
        wt = threading.Thread(target=web_srv.serve_forever, daemon=True)
        wt.start()

        def _req(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
            conn = http.client.HTTPConnection("127.0.0.1", web_port, timeout=60)
            try:
                raw = json.dumps(body).encode("utf-8") if body is not None else b""
                hdrs = {
                    "Host": f"127.0.0.1:{web_port}",
                    "Origin": f"http://127.0.0.1:{web_port}",
                    "X-Ally-Token": tok,
                }
                if body is not None:
                    hdrs["Content-Type"] = "application/json"
                conn.request(method, path, body=raw, headers=hdrs)
                resp = conn.getresponse()
                txt = resp.read().decode("utf-8")
                return resp.status, (json.loads(txt) if txt else {})
            finally:
                conn.close()

        try:
            # 1. While awake: enable phone_companion, start TLS listener, and cache overview snapshot to disk
            st_en_awake, _ = _req(
                "POST",
                "/api/capabilities/setup",
                {"capability_id": "phone_companion", "action_id": "enable_phone_companion"},
            )
            self.assertEqual(st_en_awake, 200)
            st_pair_awake, _ = _req("POST", "/api/mobile/pair-start", {})
            self.assertEqual(st_pair_awake, 200)
            self.assertIsNotNone(web_st._mobile_tls_server)

            st_ov_awake, ov_awake = _req("GET", "/api/overview?force=1")
            self.assertEqual(st_ov_awake, 200)
            self.assertFalse(ov_awake["is_offline_cache"])
            self.assertEqual(ov_awake["capabilities"]["capabilities"]["phone_companion"]["state"], "ready")
            self.assertEqual(ov_awake["capabilities"]["capabilities"]["emulation"]["state"], "needs_setup")
            self.assertEqual(ov_awake["capabilities"]["capabilities"]["saves"]["state"], "ready")

            # 2. Handheld goes to Hibernate/sleep
            sim_tx.online = False
            web_st.invalidate_cache()

            # Hide and restore optional tab while offline -> immediately reflected in GET /api/overview?force=1 and GET /api/capabilities
            st_hide, hide_out = _req(
                "POST",
                "/api/capabilities/setup",
                {"capability_id": "emulation", "action_id": "hide_capability"},
            )
            self.assertEqual(st_hide, 200)
            self.assertEqual(hide_out["updated_capability"]["state"], "hidden")

            st_ov_off1, ov_off1 = _req("GET", "/api/overview?force=1")
            self.assertEqual(st_ov_off1, 200)
            self.assertTrue(ov_off1["is_offline_cache"])
            self.assertEqual(ov_off1["capabilities"]["capabilities"]["emulation"]["state"], "hidden")
            self.assertEqual(ov_off1["capabilities"]["capabilities"]["saves"]["state"], "ready")

            st_cap_off1, cap_off1 = _req("GET", "/api/capabilities")
            self.assertEqual(st_cap_off1, 200)
            self.assertEqual(cap_off1["capabilities"]["emulation"]["state"], "hidden")
            self.assertEqual(cap_off1["capabilities"]["saves"]["state"], "ready")

            st_show, show_out = _req(
                "POST",
                "/api/capabilities/setup",
                {"capability_id": "emulation", "action_id": "show_capability"},
            )
            self.assertEqual(st_show, 200)
            self.assertEqual(show_out["updated_capability"]["state"], "needs_setup")
            _, ov_off2 = _req("GET", "/api/overview?force=1")
            self.assertEqual(ov_off2["capabilities"]["capabilities"]["emulation"]["state"], "needs_setup")

            # 3. POST /api/config updates to hidden_features and nexus_api_key immediately propagate while offline
            st_cfg, _ = _req(
                "POST",
                "/api/config",
                {
                    "hidden_features": ["streaming"],
                    "nexus_api_key": "offline_test_nexus_key_99",
                },
            )
            self.assertEqual(st_cfg, 200)
            _, ov_off3 = _req("GET", "/api/overview?force=1")
            self.assertEqual(ov_off3["capabilities"]["capabilities"]["streaming"]["state"], "hidden")
            self.assertTrue(
                ov_off3["capabilities"]["capabilities"]["mods"]["sub_capabilities"]["nexus"]["has_api_key"]
            )
            _, cap_off3 = _req("GET", "/api/capabilities")
            self.assertEqual(cap_off3["capabilities"]["streaming"]["state"], "hidden")
            self.assertTrue(
                cap_off3["capabilities"]["mods"]["sub_capabilities"]["nexus"]["has_api_key"]
            )

            # 4. Disable phone_companion while asleep -> stops TLS listener, updates offline capabilities, and blocks POST /api/mobile/pair-start
            st_dis, dis_out = _req(
                "POST",
                "/api/capabilities/setup",
                {"capability_id": "phone_companion", "action_id": "disable_phone_companion"},
            )
            self.assertEqual(st_dis, 200)
            self.assertEqual(dis_out["updated_capability"]["state"], "needs_setup")
            self.assertIsNone(web_st._mobile_tls_server)

            _, ov_off4 = _req("GET", "/api/overview?force=1")
            self.assertEqual(ov_off4["capabilities"]["capabilities"]["phone_companion"]["state"], "needs_setup")
            _, cap_off4 = _req("GET", "/api/capabilities")
            self.assertEqual(cap_off4["capabilities"]["phone_companion"]["state"], "needs_setup")

            st_pair_blocked, pair_blocked = _req("POST", "/api/mobile/pair-start", {})
            self.assertEqual(st_pair_blocked, 400, pair_blocked)
            self.assertIsNone(web_st._mobile_tls_server)

            # 5. Re-enable phone_companion while asleep -> updates offline capabilities to ready
            st_reen, reen_out = _req(
                "POST",
                "/api/capabilities/setup",
                {"capability_id": "phone_companion", "action_id": "enable_phone_companion"},
            )
            self.assertEqual(st_reen, 200)
            self.assertEqual(reen_out["updated_capability"]["state"], "ready")
            _, ov_off5 = _req("GET", "/api/overview?force=1")
            self.assertEqual(ov_off5["capabilities"]["capabilities"]["phone_companion"]["state"], "ready")
        finally:
            with contextlib.suppress(OSError):
                web_st.stop_mobile_tls_server()
            web_srv.shutdown()
            web_srv.server_close()


if __name__ == "__main__":
    unittest.main()
