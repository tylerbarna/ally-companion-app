"""Checks for problems that only showed up against a real handheld."""

from __future__ import annotations

import base64
import contextlib
import ctypes
import html
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from threading import Event, Thread
from typing import Any
from unittest import mock

from ally_companion import macos_app
from ally_companion.config import CompanionConfig
from ally_companion.discovery.services import SERVICE_STATE_REMOTE_SNIPPET
from ally_companion.discovery.xbox import XBOX_ADDON_REMOTE_SNIPPET
from ally_companion.features import (
    battery,
    capabilities,
    media,
    saves,
    snapshot,
    storage,
    streaming,
    travel,
)
from ally_companion.features.capabilities import inspect_capabilities
from ally_companion.jobs import JobCancelledError
from ally_companion.pairing_wizard import build_handheld_bootstrap_bundle
from ally_companion.safety import SafetyViolationError
from ally_companion.sync import load_cached_handheld_snapshot, save_cached_handheld_snapshot
from ally_companion.transport.base import CommandResult
from ally_companion.transport.ssh import SshTransport
from ally_companion.web import native_window, ui
from ally_companion.web.server import create_server
from tests.test_wave3_mods_ecosystem import _TempHandheldTransport

_BIG = 0x2A85C3D0000


class _Fn:
    """Mimics a ctypes function: a pointer result is cut to 32 bits unless ``restype`` says otherwise."""

    def __init__(self, impl, *, pointer=False):
        self.impl, self.pointer, self.restype, self.argtypes = impl, pointer, None, None

    def __call__(self, *args):
        out = self.impl(*args)
        return out & 0xFFFFFFFF if self.pointer and self.restype is not ctypes.c_void_p else out


class _Advapi:
    def __init__(self, state: int):
        def query(handle, ref):
            ref._obj[1] = state
            return int(handle == _BIG + 1)

        self.OpenSCManagerW = _Fn(lambda *_: _BIG, pointer=True)
        self.OpenServiceW = _Fn(lambda scm, name, _a: _BIG + 1 if scm == _BIG and name == "There" else 0, pointer=True)
        self.QueryServiceStatus = _Fn(query)
        self.CloseServiceHandle = _Fn(lambda *_: 1)


def _service_state(name: str, state: int = 4, error: int = 1060) -> str:
    env: dict = {}
    exec(SERVICE_STATE_REMOTE_SNIPPET, env)  # noqa: S102
    env["os"] = types.SimpleNamespace(name="nt")
    windll = types.SimpleNamespace(advapi32=_Advapi(state))
    with (
        mock.patch.object(ctypes, "windll", windll, create=True),
        mock.patch.object(ctypes, "GetLastError", lambda: error, create=True),
    ):
        return env["ally_service_state"](name)


class ServiceStateTests(unittest.TestCase):
    def test_full_size_handles_survive(self) -> None:
        self.assertEqual(_service_state("There"), "Running")
        self.assertEqual(_service_state("There", state=1), "Stopped")

    def test_missing_and_forbidden_are_different_answers(self) -> None:
        self.assertEqual(_service_state("Gone"), "Not installed")
        self.assertEqual(_service_state("Hidden", error=5), "Unknown")

    def test_every_check_uses_the_shared_version(self) -> None:
        for module in (capabilities, saves, snapshot, streaming, travel):
            text = Path(module.__file__).read_text(encoding="utf-8")
            self.assertNotIn("OpenSCManagerW", text, module.__name__)
            self.assertIn("ally_service_state(", text, module.__name__)


class TravelAnswersTests(unittest.TestCase):
    def _check(self, check_id: str, **probe) -> dict:
        base = {"pbutton_all_hibernate": True, "hibernate_available": True, "rtcwake_dc": 0, "active_wake_timers": []}
        report = travel.evaluate_travel_readiness({**base, **probe})
        return next(c for c in report["checks"] if c["id"] == check_id)

    def test_a_blocked_wake_timer_is_not_a_warning(self) -> None:
        timer = ["Timer set by svchost.exe"]
        self.assertEqual(self._check("bag_safe_sleep_guard", active_wake_timers=timer)["status"], "ready")
        for allowed in (1, None):
            got = self._check("bag_safe_sleep_guard", active_wake_timers=timer, rtcwake_dc=allowed)
            self.assertEqual(got["status"], "advisory", allowed)

    def test_a_backup_from_elsewhere_does_not_count_as_ours(self) -> None:
        env: dict = {}
        exec(travel._TRAVEL_PROBE_REMOTE_SNIPPET, env)  # noqa: S102
        with tempfile.TemporaryDirectory() as td:
            mine, by_hand = Path(td) / "Saves", Path(td) / "SaveBackups"
            (by_hand / "stardew").mkdir(parents=True)
            (by_hand / "stardew" / "stardew-saves.zip").write_bytes(b"x")
            ours, _dirs, other = env["_latest_backup_mtime_in_roots"]([str(mine), str(by_hand)])
            self.assertEqual(ours, 0.0)
            got = self._check("save_backup_freshness", latest_backup_epoch=ours, other_backup=other)
            self.assertEqual(got["status"], "advisory")
            self.assertIn("may not cover every game", got["detail"])
            (by_hand / "EmuDeckSaves_20261222_080000.zip").write_bytes(b"x")
            self.assertGreater(env["_latest_backup_mtime_in_roots"]([str(by_hand)])[0], 0.0)


class GameBarNameTests(unittest.TestCase):
    def test_game_name_is_read_from_the_file_name(self) -> None:
        source = Path(media.__file__).read_text(encoding="utf-8")
        start = source.index("_GAMEBAR_STAMP = ")
        env: dict = {}
        exec("import os, re\n" + source[start : source.index("def _compute_media_id", start)], env)  # noqa: S102
        name = env["_game_from_gamebar_name"]
        self.assertEqual(name("Hades 3_12_2026 9_37_24 PM (2).png"), "Hades")
        self.assertEqual(name("Portal 2 2025-11-16 20-22-10.mp4"), "Portal 2")
        self.assertEqual(name("AlienAfterlife (64-bit, PCD3D_SM5) 2_16_2025 9_54_52 PM.jpg"), "AlienAfterlife")
        self.assertEqual(name("holiday photo.png"), "")


class XboxAddonTests(unittest.TestCase):
    def test_only_startable_packages_count_as_games(self) -> None:
        env: dict = {}
        exec(XBOX_ADDON_REMOTE_SNIPPET, env)  # noqa: S102
        is_addon = env["ally_xbox_is_addon"]
        with tempfile.TemporaryDirectory() as td:
            for name, body in {
                "Hi-Fi RUSH": '<Package><Applications><Application Id="Game"/></Applications></Package>',
                "-CAT- T-shirt": "<Package><Dependencies/></Package>",
                "Unreadable": "",
            }.items():
                content = Path(td) / name / "Content"
                content.mkdir(parents=True)
                (content / "appxmanifest.xml").write_text(body, encoding="utf-8")
            (Path(td) / "GameSave" / "wgs").mkdir(parents=True)
            (Path(td) / "Bare Folder").mkdir()
            found = {p.name: is_addon(str(p)) for p in Path(td).iterdir()}
        self.assertEqual(
            found,
            {"Hi-Fi RUSH": False, "-CAT- T-shirt": True, "Unreadable": False, "GameSave": True, "Bare Folder": False},
        )


class LastVisitTests(unittest.TestCase):
    def _get(self, cfg: CompanionConfig, *, saved: bool, path: str = "/api/overview?cached=1") -> dict:
        with tempfile.TemporaryDirectory() as td, mock.patch.dict("os.environ", {"ALLY_COMPANION_CONFIG_DIR": td}):
            if saved:
                snap = {"hardware": {"friendly_name": "Ally"}, "games": [{"id": "1", "name": "Hades", "store": "steam"}]}
                save_cached_handheld_snapshot(snap, cfg=cfg)
            server, state = create_server(port=0, demo=False, cfg=cfg)
            transport = mock.Mock(side_effect=AssertionError("must not contact the handheld"))
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                with mock.patch.object(type(state), "make_transport", transport):
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{server.server_address[1]}{path}", headers={"X-Ally-Token": state.token}
                    )
                    with urllib.request.urlopen(req, timeout=60) as res:
                        return json.loads(res.read())["snapshot"]
            finally:
                server.shutdown()
                server.server_close()

    def test_last_visit_is_served_without_contacting_the_handheld(self) -> None:
        got = self._get(CompanionConfig(mode="remote_ssh", host="ally"), saved=True)
        self.assertTrue(got["is_connecting"])
        self.assertFalse(got["connection"]["ok"])
        self.assertEqual([g["name"] for g in got["all_games"]], ["Hades"])

    def test_a_read_that_breaks_off_keeps_the_last_visit(self) -> None:
        cfg = CompanionConfig(mode="remote_ssh", host="ally")
        good = {"hardware": {"friendly_name": "Ally"}, "games": [{"id": "1", "name": "Hades", "store": "steam"}]}
        transport = mock.Mock(mode_name="remote_ssh")
        transport.probe.return_value = {"ok": True}
        transport.run_python.return_value = CommandResult(255, "", "Connection reset by peer")
        with tempfile.TemporaryDirectory() as td, mock.patch.dict("os.environ", {"ALLY_COMPANION_CONFIG_DIR": td}):
            save_cached_handheld_snapshot(good, cfg=cfg)
            server, state = create_server(port=0, demo=False, cfg=cfg)
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                with mock.patch.object(type(state), "make_transport", return_value=transport):
                    url = f"http://127.0.0.1:{server.server_address[1]}/api/overview?force=1"
                    req = urllib.request.Request(url, headers={"X-Ally-Token": state.token})
                    with urllib.request.urlopen(req, timeout=60) as res:
                        got = json.loads(res.read())
            finally:
                server.shutdown()
                server.server_close()
            self.assertFalse(got["connection"]["ok"])
            self.assertIn("dropped", got["warnings"][0])
            self.assertEqual([g["name"] for g in got["games"]], ["Hades"])
            self.assertEqual([g["name"] for g in load_cached_handheld_snapshot(cfg=cfg)["games"]], ["Hades"])
            save_cached_handheld_snapshot({**good, "games": [], "system": {"raw_error": "x"}}, cfg=cfg)
            self.assertIsNone(load_cached_handheld_snapshot(cfg=cfg))

    def test_nothing_to_show_before_the_first_visit(self) -> None:
        self.assertIsNone(self._get(CompanionConfig(mode="remote_ssh", host="ally"), saved=False))
        self.assertIsNone(self._get(CompanionConfig(mode="remote_ssh", host=""), saved=False))


class GameOrderTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_mod_list_puts_supported_games_first_and_skips_soundtracks(self) -> None:
        page = ui.render_console_html("t")
        def cut(start: str, end: str) -> str:
            i = page.index(start)
            return page[i : page.index(end, i)]

        js = (
            cut("const MOD_KIND_LABELS", "function modKindLabel")
            + cut("function byGameName", "function renderGamesTable")
            + cut("function hasKnownModTool", "function renderModsSidebar")
            + """
const g=(name,adapter)=>({name,adapter});
console.log(JSON.stringify(moddableGames({games:[g("Zork","generic"),g("Entropy Soundtrack","generic"),
  g("Bastion","generic"),g("Stardew Valley","smapi")]}).map((x)=>x.name)));"""
        )
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), ["Stardew Valley", "Bastion", "Zork"], out.stderr)


@unittest.skipUnless(shutil.which("node"), "needs Node")
class MessageTests(unittest.TestCase):
    def test_a_refresh_clears_its_own_error_but_not_a_result(self) -> None:
        html = ui.render_console_html("t")
        def cut(start: str) -> str:
            at = html.index(start)
            return html[at:html.index("\n}\n", at) + 3]
        js = """
const els = {};
const document = {getElementById: (id) => els[id] ||= {classList: {toggle() {}, add() {}, remove() {}}, setAttribute() {}, removeAttribute() {}, hidden: true, innerHTML: "", textContent: ""}};
const esc = (v) => String(v); const renderState = () => {}; const refreshHandheldAppStatus = async () => {};
const isConnected = false; const showInDialog = () => {}; let selectedModGameId = ""; let stateCache = null; let answer; const api = async () => { if (answer instanceof Error) throw answer; return answer; };
""" + cut("let refreshProblemShown") + cut("function nothingReadYet") + cut("function hasHandheld") + cut("const turning = new Map") + cut("async function refreshAll") + cut("async function readEverything") + """
(async () => {
  const seen = [];
  const box = () => (els.statusBanner.hidden ? "" : els.statusBanner.innerHTML.match(/<span>(.*?)<.span>/)[1]);
  answer = {warnings: ["Low space"]};
  showBanner("6 games backed up"); await refreshAll(); seen.push(box(), els.headsUpBanner.textContent);
  answer = new Error("Not answering"); await refreshAll(); seen.push(box());
  answer = {warnings: []}; await refreshAll(); seen.push(box(), els.headsUpBanner.hidden);
  console.log(JSON.stringify(seen));
})();
"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(
            json.loads(out.stdout or "null"), ["6 games backed up", "Heads up: Low space", "Not answering", "", True], out.stderr
        )


class ConnectingTests(unittest.TestCase):
    """The first thing a new user meets: typing an address and choosing Connect."""

    def _probe(self, stderr: str, user: str = "alex") -> dict[str, Any]:
        failed = subprocess.CompletedProcess(["ssh"], 255, "", stderr)
        with mock.patch("ally_companion.transport.ssh.subprocess.run", return_value=failed):
            return SshTransport(host="192.168.1.45", ssh_user=user).probe()

    def test_each_failure_says_what_to_do(self) -> None:
        cases = {
            "ssh: connect to host 192.168.1.45 port 22: Operation timed out": "no_answer",
            "ssh: connect to host 192.168.1.45 port 22: No route to host": "no_answer",
            "ssh: connect to host 192.168.1.45 port 22: Connection refused": "refused",
            "ssh: Could not resolve hostname x: nodename nor servname provided, or not known": "name_not_found",
            "alex@192.168.1.45: Permission denied (publickey,keyboard-interactive).": "not_accepted",
            "Received disconnect from 192.168.1.45 port 22:2: Too many authentication failures": "not_accepted",
            "kex_exchange_identification: something new": "failed",
        }
        for stderr, code in cases.items():
            with self.subTest(stderr=stderr):
                out = self._probe(stderr)
                self.assertEqual(out["error_code"], code)
                self.assertEqual(out["detail"], stderr)
                self.assertGreaterEqual(len(out["tips"]), 2)
                for text in (out["message"], *out["tips"]):
                    self.assertNotRegex(text, r"(?i)ssh|port|publickey|hostname|known_hosts")
        self.assertIn("Fill in the Windows account name", self._probe("Permission denied", user="")["tips"][0])

    def test_the_main_page_also_says_how_to_fix_it(self) -> None:
        changed = subprocess.CompletedProcess(["ssh"], 255, "", "REMOTE HOST IDENTIFICATION HAS CHANGED!")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            server, state = create_server(port=0, cfg=CompanionConfig(mode="remote_ssh", host="192.168.1.45"))
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                req = urllib.request.Request(f"http://127.0.0.1:{state.port}/api/overview?force=1", headers={"X-Ally-Token": state.token})
                with (
                    mock.patch("ally_companion.transport.ssh.subprocess.run", return_value=changed),
                    urllib.request.urlopen(req, timeout=60) as resp,
                ):
                    shown = " ".join(json.loads(resp.read())["warnings"])
            finally:
                server.shutdown()
                server.server_close()
        self.assertIn("not the one this computer remembers", shown)
        self.assertIn("ssh-keygen -R 192.168.1.45", shown)

    def test_no_answer_does_not_show_the_command_that_was_run(self) -> None:
        late = subprocess.TimeoutExpired(["ssh", "-i", "secret-path"], 8)
        with mock.patch("ally_companion.transport.ssh.subprocess.run", side_effect=late):
            out = SshTransport(host="192.168.1.45").probe()
        self.assertEqual(out["error_code"], "no_answer")
        self.assertNotIn("secret-path", json.dumps(out))

    def test_only_the_pairing_key_is_offered(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / "key"
            self.assertNotIn("IdentitiesOnly=yes", SshTransport(host="ally", ssh_key=str(key))._base_cmd())
            key.write_text("x")
            self.assertIn("IdentitiesOnly=yes", SshTransport(host="ally", ssh_key=str(key))._base_cmd())
        self.assertNotIn("IdentitiesOnly=yes", SshTransport(host="ally")._base_cmd())

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_a_mistyped_address_is_caught_before_connecting(self) -> None:
        html = ui.render_console_html("t")
        start = html.index("function addressProblem(")
        fine = ["192.168.1.45", "ally", "rog-ally.local", "100.64.0.1", "fe80::1%en0"]
        wrong = ["", "192.168.1.", "192.168.1", "192.168.1.450", "192.168 1.45", "my ally", "192.168.1.45,"]
        js = html[start:html.index("\n}\n", start) + 3] + f"console.log(JSON.stringify({json.dumps(fine + wrong)}.map((h) => !addressProblem(h))))"
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [True] * len(fine) + [False] * len(wrong), out.stderr)


class PairingFileTests(unittest.TestCase):
    """What the handheld shows after a double-click. Stand-in scripts are used, so no real setup ever runs."""

    STUB = """param([switch]$DryRun, [switch]$ShowResult, [switch]$InstallPython, [switch]$IncludeTailscaleSubnet, [switch]$ReplaceExistingConfig)
if ($DryRun) { if ($env:STUB_CUSTOM) { 'Would stop: x' }; exit 0 }
if ($ShowResult) { 'RESULT SHOWN'; exit 0 }
'SETUP RAN'
if ($env:STUB_FAIL) { throw 'broken' }
"""

    def _files(self) -> dict[str, str]:
        wire = b"\0\0\0\x0bssh-ed25519\0\0\0 " + b"\x07" * 32
        data = build_handheld_bootstrap_bundle("ssh-ed25519 " + base64.b64encode(wire).decode() + " test@pc")
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            return {n: zf.read(n).decode("utf-8") for n in zf.namelist() if not n.endswith(".zip")}

    @unittest.skipUnless(sys.platform == "win32", "needs Windows")
    def test_every_ending_of_the_double_click_file(self) -> None:
        cmd = self._files()["1-Double-Click-To-Pair-Handheld.cmd"]
        ask = "Start-Process -FilePath $env:ALLY_SELF_CMD -Verb RunAs -ErrorAction Stop"
        self.assertEqual((cmd.count("net session >nul 2>&1"), cmd.count(ask)), (1, 1))
        cmd = cmd.replace(ask, "throw 'declined'")

        def run(permission: str, **env: str) -> tuple[int, str]:
            with tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / "Setup-Handheld-Remote.ps1").write_text(self.STUB, encoding="ascii")
                (Path(tmp) / "Install-Handheld-LocalApp.ps1").write_text("exit 1", encoding="ascii")
                file = Path(tmp) / "pair.cmd"
                file.write_bytes(cmd.replace("net session >nul 2>&1", permission).encode())
                out = subprocess.run(
                    ["cmd.exe", "/c", str(file)], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                    timeout=90, check=False, env={**os.environ, **env},
                )
                return out.returncode, out.stdout

        code, text = run("ver >nul")
        self.assertEqual(code, 0, text)
        self.assertLess(text.index("SETUP RAN"), text.index("Ally Companion was not added here"))
        self.assertLess(text.index("Ally Companion was not added here"), text.index("RESULT SHOWN"))
        self.assertNotIn("did not finish", text)

        code, text = run("ver >nul", STUB_FAIL="1")
        self.assertEqual(code, 1, text)
        self.assertIn("this handheld is not paired yet", text)
        self.assertNotIn("RESULT SHOWN", text)

        code, text = run("cmd /c exit 1")
        self.assertEqual(code, 1, text)
        self.assertIn("double-click this file and choose Yes", text)
        self.assertNotIn("SETUP RAN", text)

        code, text = run("ver >nul", STUB_CUSTOM="1")
        self.assertEqual(code, 1, text)
        self.assertIn("Nothing was changed.", text)
        self.assertNotIn("SETUP RAN", text)
        self.assertNotIn("Would stop", text)

    @unittest.skipUnless(sys.platform == "win32", "needs Windows")
    def test_the_result_names_one_address_and_what_is_left_to_do(self) -> None:
        def show(category: str, *addresses: tuple[str, int], python: bool = True) -> str:
            ips = ",".join(
                f"[pscustomobject]@{{IPAddress='{ip}';InterfaceIndex={idx};InterfaceAlias='Net{idx}';AddressState='Preferred'}}"
                for ip, idx in addresses
            )
            fakes = f"""
function Get-NetIPAddress {{ @({ips}) }}
function Get-NetAdapter {{ [pscustomobject]@{{Status='Up';ifIndex=7}} }}
function Get-NetRoute {{ @([pscustomobject]@{{InterfaceIndex=7}}, [pscustomobject]@{{InterfaceIndex=3}}) }}
function Get-NetConnectionProfile {{ [pscustomobject]@{{NetworkCategory='{category}';InterfaceAlias='Wi-Fi';Name='HomeNet'}} }}
"""
            if not python:
                fakes += "function Get-ChildItem {}; function Get-Item {}; function Get-Command {}\n"
            script = Path(__file__).resolve().parents[1] / "setup" / "Setup-Handheld-Remote.ps1"
            with tempfile.TemporaryDirectory() as tmp:
                runner = Path(tmp) / "run.ps1"
                runner.write_text(f"{fakes}& '{script}' -ShowResult\n", encoding="ascii")
                out = subprocess.run(
                    ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(runner)],
                    capture_output=True, text=True, timeout=60, check=False,
                )
            self.assertEqual((out.returncode, out.stderr.strip()), (0, ""))
            return out.stdout

        text = show("Private", ("192.168.1.50", 3), ("192.168.1.45", 7))
        self.assertIn("Pairing setup succeeded!", text)
        self.assertRegex(text, r"Windows Account Name : \S")
        self.assertRegex(text, r"Handheld address     : 192\.168\.1\.45\s")
        self.assertIn("does not work, try: 192.168.1.50", text)
        self.assertNotIn("DO THIS FIRST", text)

        text = show("Public", ("192.168.1.45", 7), python=False)
        self.assertIn("DO THIS FIRST", text)
        self.assertIn("'HomeNet' as Public", text)
        self.assertIn("Python is missing", text)
        self.assertNotIn("does not work, try", text)

        self.assertIn("not on a network", show("Private"))

    def test_undo_help_points_to_something_the_handheld_has(self) -> None:
        script = self._files()["Setup-Handheld-Remote.ps1"]
        self.assertNotIn("Run setup\\Undo-Handheld-Remote.ps1 to restore", script)
        self.assertIn("Health & Settings > Technical details", script)
        self.assertIn("Technical details and removing remote access", ui.render_console_html("t"))


class SendFileTests(unittest.TestCase):
    """Sending a file runs as a job: it shows progress, can be stopped, and never leaves half a file."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.inbox = self.base / "Inbox"
        self.inbox.mkdir()
        self.halfway, self.go_on = Event(), Event()
        test = self

        class Slow(_TempHandheldTransport):
            """Pauses in the middle of the copy, so the test can look at it."""

            def upload_file(self, local_path: Any, remote_win_path: str, *, chunk_size: int = 0, progress_cb: Any = None) -> dict[str, Any]:
                class Watch:
                    raise_if_cancelled = staticmethod(progress_cb.raise_if_cancelled)

                    def update(self, **kw: Any) -> None:
                        progress_cb.update(**kw)
                        if kw["bytes_done"] == 8192:
                            test.halfway.set()
                            test.go_on.wait(20)

                return super().upload_file(local_path, remote_win_path, chunk_size=4096, progress_cb=Watch())

        root = {"id": "inbox", "path": str(self.inbox), "writable": True, "free_bytes": 50 * 1024**3}
        for patcher in (
            mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.base / "cfg")}),
            mock.patch("ally_companion.features.transfers._get_validated_root", return_value=(None, root)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        server, self.state = create_server(
            port=0, cfg=CompanionConfig(mode="remote_ssh", host="192.168.1.45"), transport_override=Slow())
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.addCleanup(self.go_on.set)

    def _send(self, data: bytes, *, overwrite: str = "0") -> Any:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.state.port}/api/transfer/upload", data=data,
            headers={"X-Ally-Token": self.state.token, "X-Background": "1", "X-File-Name": "My%20Mod.zip",
                     "X-Root-Id": "inbox", "X-Overwrite": overwrite})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read())["job"]["job_id"]

    def _end(self, job_id: str) -> Any:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            job = self.state.job_manager.get(job_id)
            if job.status in ("completed", "failed", "cancelled"):
                break
            time.sleep(0.02)
        self.assertEqual(list(self.state.get_staging_root().glob("up_*")), [])  # no copy stays on this computer
        return job

    def test_progress_is_shown_and_the_file_arrives(self) -> None:
        data = os.urandom(16384)
        job_id = self._send(data)
        self.assertTrue(self.halfway.wait(20))
        job = self.state.job_manager.get(job_id)
        self.assertEqual((job.job_type, job.status, job.bytes_done, job.bytes_total, job.progress_pct),
                         ("transfer.send", "running", 8192, 16384, 50.0))
        self.go_on.set()
        job = self._end(job_id)
        self.assertEqual((job.status, job.message), ("completed", "Sent My Mod.zip. The copy was checked."))
        self.assertEqual((self.inbox / "My Mod.zip").read_bytes(), data)

    def test_stop_keeps_the_old_file_and_leaves_no_half_file(self) -> None:
        (self.inbox / "My Mod.zip").write_bytes(b"old")
        job_id = self._send(os.urandom(16384), overwrite="1")
        self.assertTrue(self.halfway.wait(20))
        self.state.job_manager.cancel(job_id)
        self.go_on.set()
        self.assertEqual(self._end(job_id).status, "cancelled")
        self.assertEqual([(p.name, p.read_bytes()) for p in self.inbox.iterdir()], [("My Mod.zip", b"old")])

    def test_a_file_that_is_there_is_not_replaced_unasked(self) -> None:
        (self.inbox / "My Mod.zip").write_bytes(b"old")
        job = self._end(self._send(b"new"))
        self.assertEqual(job.status, "failed")
        self.assertIn("already exists in that folder on the handheld", str(job.error))
        self.assertNotIn("=True", str(job.error))
        self.assertEqual((self.inbox / "My Mod.zip").read_bytes(), b"old")

    def test_it_is_refused_while_something_else_runs(self) -> None:
        with (
            self.state.lock_manager.acquire("saves.backup", holder="test"),
            self.assertRaises(urllib.error.HTTPError) as caught,
        ):
            self._send(b"new")
        self.assertEqual(caught.exception.code, 409)
        caught.exception.close()
        self.assertEqual(list(self.state.get_staging_root().glob("up_*")), [])

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_the_words_beside_the_bar(self) -> None:
        html = ui.render_console_html("t")

        def part(start: str) -> str:
            at = html.index(start)
            return html[at:html.index("\n}\n", at) + 3]

        js = part("let jobPace = null;") + part("function fileProgressText(") + """
const fmtGib = (n) => `${n / 1024 ** 2} MiB`;
const m = 1024 ** 2, j = (pct, done, total) => ({job_id: "a", progress_pct: pct, bytes_done: done * m, bytes_total: total * m});
console.log(JSON.stringify([j(0, 0, 0), j(50.7, 5, 10), j(50, 1024, 2048), j(100, 10, 10)].map((x) => fileProgressText("Sending", "a.zip", x))));"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [
            "Sending a.zip...", "Sending a.zip · 50% · 5 MiB of 10 MiB", "Sending a.zip · 50% · 1.0 of 2.0 GiB",
            "Checking the copy of a.zip...",
        ], out.stderr)


class FetchFileTests(unittest.TestCase):
    """Downloading from the handheld runs as a job, and the browser then saves the finished file once."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.inbox = self.base / "Inbox"
        self.inbox.mkdir()
        self.data = os.urandom(16384)
        (self.inbox / "My Clip.mp4").write_bytes(self.data)
        self.halfway, self.go_on = Event(), Event()
        test = self

        class Slow(_TempHandheldTransport):
            def download_file(self, remote_win_path: str, local_path: Any, *, chunk_size: int = 0, progress_cb: Any = None) -> dict[str, Any]:
                def watch(done: int, total: int) -> None:
                    progress_cb(done, total)
                    if done == 8192:
                        test.halfway.set()
                        test.go_on.wait(20)
                        progress_cb(done, total)

                return super().download_file(remote_win_path, local_path, chunk_size=4096, progress_cb=watch)

        root = {"id": "inbox", "path": str(self.inbox), "writable": True, "free_bytes": 50 * 1024**3}
        for patcher in (
            mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.base / "cfg")}),
            mock.patch("ally_companion.features.transfers._get_validated_root", return_value=(None, root)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.server, self.state = create_server(
            port=0, cfg=CompanionConfig(mode="remote_ssh", host="192.168.1.45"), transport_override=Slow())
        Thread(target=self.server.serve_forever, daemon=True).start()
        for stop in (self.state.cleanup, self.server.server_close, self.server.shutdown, self.go_on.set):
            self.addCleanup(stop)

    def _start(self, name: str = "My Clip.mp4") -> str:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.state.port}/api/transfer/fetch",
            data=json.dumps({"root_id": "inbox", "rel_path": name}).encode(),
            headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read())["job"]["job_id"]

    def _end(self, job_id: str) -> Any:
        self.go_on.set()
        deadline = time.monotonic() + 20
        while self.state.job_manager.get(job_id).status in ("queued", "running") and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.state.job_manager.get(job_id)

    def _save(self, ticket: str, *, signed_in: bool = True) -> Any:
        cookie = f"{self.state.session_cookie_name}={self.state._session_cookie}" if signed_in else "x=y"
        url = f"http://127.0.0.1:{self.state.port}/api/transfer/ready?ticket={ticket}"
        return urllib.request.urlopen(urllib.request.Request(url, headers={"Cookie": cookie}), timeout=60)

    def _kept(self) -> list[Path]:
        return [p for p in self.state.get_staging_root().rglob("*") if p.is_file()]

    def test_progress_is_shown_and_the_file_is_handed_over_once(self) -> None:
        job_id = self._start()
        self.assertTrue(self.halfway.wait(20))
        job = self.state.job_manager.get(job_id)
        self.assertEqual((job.job_type, job.status, job.progress_pct), ("transfer.fetch", "running", 50.0))
        # Closing the window ends a download, because nobody would be there to save the file.
        self.assertFalse(native_window._has_running_job(self.server))
        job = self._end(job_id)
        self.assertEqual((job.status, job.result["bytes"]), ("completed", 16384), job.error)
        ticket = job.result["ticket"]
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._save(ticket, signed_in=False)
        self.assertEqual(caught.exception.code, 403)
        caught.exception.close()
        with self._save(ticket) as resp:
            self.assertIn("My%20Clip.mp4", resp.headers["Content-Disposition"])
            self.assertEqual(resp.read(), self.data)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._save(ticket)
        self.assertEqual(caught.exception.code, 404)
        caught.exception.close()
        self.assertEqual(self._kept(), [])

    def test_stopping_or_failing_leaves_nothing_on_this_computer(self) -> None:
        job_id = self._start()
        self.assertTrue(self.halfway.wait(20))
        self.state.job_manager.cancel(job_id)
        self.assertEqual(self._end(job_id).status, "cancelled")
        self.assertIn("no longer on the handheld", str(self._end(self._start("gone.mp4")).error))
        with mock.patch("ally_companion.web.server.shutil.disk_usage", return_value=mock.Mock(free=1024**3)):
            self.assertIn("not have enough free space", str(self._end(self._start()).error))
        self.assertEqual(self._kept(), [])
        self.assertEqual((self.inbox / "My Clip.mp4").read_bytes(), self.data)

    def test_a_file_nobody_saved_goes_when_the_next_one_arrives(self) -> None:
        old = self._end(self._start()).result["ticket"]
        new = self._end(self._start()).result["ticket"]
        self.assertEqual(len(self._kept()), 1)
        with self.assertRaises(urllib.error.HTTPError) as caught:
            self._save(old)
        caught.exception.close()
        with self._save(new) as resp:
            self.assertEqual(resp.read(), self.data)


class SyncSavesTests(unittest.TestCase):
    """Sync Now with saves runs as a job, so the page can show how far it is and stop it."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        game = self.base / "Handheld" / "Saves" / "Hades"
        game.mkdir(parents=True)
        (game / "a.sav").write_bytes(b"save" * 100)
        (game / "mapping.yaml").write_text("name: Hades\n", encoding="utf-8")
        for patcher in (
            mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.base / "cfg")}),
            mock.patch("ally_companion.sync.discover_environment", return_value=mock.Mock(backup_root=str(self.base / "Handheld"))),
            mock.patch("ally_companion.web.server.run_full_companion_sync", return_value={"device_key": "dev", "preferences": {}}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _run(self, **kw: Any) -> Any:
        server, self.state = create_server(
            port=0, cfg=CompanionConfig(mode="remote_ssh", host="192.168.1.45"), **kw)
        Thread(target=server.serve_forever, daemon=True).start()
        for stop in (self.state.cleanup, server.server_close, server.shutdown):
            self.addCleanup(stop)
        return self._again()

    def _again(self) -> Any:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.state.port}/api/sync/run", data=b'{"mirror_saves": true}',
            headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            job_id = json.loads(resp.read())["job"]["job_id"]
        deadline = time.monotonic() + 20
        while self.state.job_manager.get(job_id).status in ("queued", "running") and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.state.job_manager.get(job_id)

    def test_it_says_what_was_copied(self) -> None:
        job = self._run(transport_override=_TempHandheldTransport())
        self.assertEqual((job.job_type, job.status, job.result["downloaded"]), ("sync.mirror_saves", "completed", ["Hades"]), job.error)
        self.assertEqual(job.message, "Your settings now match on this computer and the handheld. Save backups copied: 1 to this computer.")
        self.assertGreater(job.bytes_total, 400)
        self.assertIn("No save backups needed copying.", self._again().message)
        with self.state.lock_manager.acquire("saves.backup", holder="test"), self.assertRaises(urllib.error.HTTPError) as caught:
            self._again()
        self.assertEqual(caught.exception.code, 409)
        caught.exception.close()

    def test_stopping_says_what_is_kept(self) -> None:
        with mock.patch("ally_companion.web.server.sync_save_snapshots", side_effect=JobCancelledError("Stopped.")):
            job = self._run(transport_override=_TempHandheldTransport())
        self.assertEqual((job.status, job.message), ("cancelled", "Stopped. Save backups that were already copied are kept."))

    def test_preview_mode_copies_nothing(self) -> None:
        with mock.patch("ally_companion.web.server.time.sleep"):
            job = self._run(demo=True)
        self.assertEqual((job.status, job.result["uploaded"]), ("completed", []))
        self.assertEqual(list(self.base.rglob("cfg/**/*.sav")), [])


class ArchiveProgressTests(unittest.TestCase):
    """Archiving a game and bringing it back show progress and can be stopped without losing the game."""

    class _Local:
        """Runs the handheld's scripts here, on temporary folders."""

        def __init__(self, on_transfer: Any = None) -> None:
            self.on_transfer = on_transfer

        def run_python(self, script: str, timeout: int = 60) -> CommandResult:
            if "_copy_game(src_dir" in script and "vdf_path =" in script and self.on_transfer:
                answer = self.on_transfer(script)
                if answer is not None:
                    return answer
            out = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=timeout, check=False)
            return CommandResult(out.returncode, out.stdout, out.stderr)

    class _Rep:
        def __init__(self) -> None:
            self.seen: list[dict[str, Any]] = []
            self.stop = Event()

        def update(self, **kw: Any) -> None:
            self.seen.append(kw)

        def is_cancelled(self) -> bool:
            return self.stop.is_set()

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.steam, self.archive = Path(tmp.name) / "Steam", Path(tmp.name) / "SteamArchive"
        self.game = self.steam / "steamapps" / "common" / "Cool Game"
        self.game.mkdir(parents=True)
        for n in range(30):
            (self.game / f"{n}.pak").write_bytes(b"x" * 5000)
        self.vdf = self.steam / "steamapps" / "libraryfolders.vdf"
        self.vdf.write_text(
            '"libraryfolders"\n{\n\t"0"\n\t{\n\t\t"path"\t\t"' + str(self.steam).replace("\\", "\\\\")
            + '"\n\t\t"apps"\n\t\t{\n\t\t\t"777"\t\t"150000"\n\t\t}\n\t}\n}\n', encoding="utf-8")
        (self.steam / "steamapps" / "appmanifest_777.acf").write_text('"AppState"\n{\n\t"appid"\t\t"777"\n}\n', encoding="utf-8")

    def _run(self, transport: Any, rep: Any, *, restore: bool = False) -> dict[str, Any]:
        lib = self.archive if restore else self.steam
        entry = {
            "id": "777", "name": "Cool Game", "store": "steam_archived" if restore else "steam", "drive": "D" if restore else "C",
            "library": str(lib), "install_dir": str(lib / "steamapps" / "common" / "Cool Game"), "installdir": "Cool Game",
            "acf_path": str(lib / "steamapps" / "appmanifest_777.acf"), "size_bytes": 150000,
        }
        room = {"fs": "NTFS", "free_bytes": 80 * 1024**3, "total_bytes": 256 * 1024**3}
        inv = {"steam_path": str(self.steam), "steam_libraries": [str(self.steam)], "games": [entry],
               "volumes": [{"letter": "C", **room}, {"letter": "D", **room}]}
        with (
            mock.patch.object(storage, "list_installed_games", return_value=inv),
            mock.patch.object(storage, "detect_hardware_profile", return_value=mock.Mock()),
            mock.patch.object(storage, "_effective_storage_hardware_model", return_value=""),
            mock.patch.object(storage, "_query_running_process_exes", return_value=[]),
            mock.patch.object(storage, "device_operation", side_effect=lambda *_a, **_k: contextlib.nullcontext()),
            mock.patch.object(storage, "_validate_steam_library_root", side_effect=lambda p: p),
            mock.patch.object(storage, "_validate_target_path_allow_posix", side_effect=lambda p: p),
        ):
            common = {"appid": "777", "dry_run": False, "progress": rep, "poll_interval_seconds": 0.05}
            if restore:
                return storage.preview_or_restore_archived_game(transport, dest_library_override=str(self.steam), **common)
            return storage.preview_or_archive_steam_game(
                transport, archive_drive_letter="D", archive_root_override=str(self.archive), **common)

    def test_archiving_and_bringing_back_report_progress(self) -> None:
        kept = self.archive / "steamapps" / "common" / "Cool Game"
        rep = self._Rep()
        self.assertTrue(self._run(self._Local(lambda _s: time.sleep(0.4)), rep)["ok"])
        self.assertEqual((len(list(kept.iterdir())), self.game.exists()), (30, False))
        self.assertNotIn("777", self.vdf.read_text(encoding="utf-8"))
        self.assertTrue(any(u.get("bytes_total") == 150000 and "bytes_done" in u for u in rep.seen))
        self.assertIn("Archived Cool Game.", rep.seen[-1]["message"])

        rep = self._Rep()
        self.assertTrue(self._run(self._Local(), rep, restore=True)["ok"])
        self.assertEqual((len(list(self.game.iterdir())), kept.exists()), (30, False))
        self.assertIn('"777"', self.vdf.read_text(encoding="utf-8"))
        self.assertEqual(rep.seen[-1]["message"], "Cool Game is back in Steam.")

    def test_stop_keeps_the_game_and_removes_the_partial_copy(self) -> None:
        rep = self._Rep()

        def until_flagged(_script: str) -> None:
            rep.stop.set()
            deadline = time.monotonic() + 20
            while not list(self.archive.glob("steamapps/.ally_cancel_*")) and time.monotonic() < deadline:
                time.sleep(0.02)

        with self.assertRaisesRegex(JobCancelledError, "still where it was, and the partial copy was removed"):
            self._run(self._Local(until_flagged), rep)
        self.assertEqual(len(list(self.game.iterdir())), 30)
        self.assertIn('"777"', self.vdf.read_text(encoding="utf-8"))
        self.assertEqual([p for p in self.archive.rglob("*") if p.is_file() or p.name == "Cool Game"], [])

    def test_an_older_archived_copy_is_never_removed(self) -> None:
        old = self.archive / "steamapps" / "common" / "Cool Game"
        old.mkdir(parents=True)
        (old / "old.pak").write_bytes(b"keep")
        with self.assertRaisesRegex(SafetyViolationError, "already a copy of Cool Game"):
            self._run(self._Local(), self._Rep())

        # The first look gets no answer, then the connection drops while stopping.
        rep, local = self._Rep(), self._Local(lambda _s: rep.stop.set() or CommandResult(255, "", "Connection reset"))
        real = local.run_python
        local.run_python = lambda script, timeout=60: (  # type: ignore[method-assign]
            CommandResult(255, "", "Connection reset") if "'exists':" in script else real(script, timeout))
        with self.assertRaisesRegex(JobCancelledError, "nothing was deleted"):
            self._run(local, rep)
        self.assertEqual((old / "old.pak").read_bytes(), b"keep")
        self.assertEqual(len(list(self.game.iterdir())), 30)

    def test_preview_mode_does_not_block_its_own_long_jobs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            server, state = create_server(port=0, demo=True)
            Thread(target=server.serve_forever, daemon=True).start()
            real, held = state.job_manager.submit, []

            def submit(*args: Any, **kwargs: Any) -> Any:
                held.append(state.lock_manager.current_lock())
                return real(*args, **kwargs)

            try:
                with mock.patch.object(state.job_manager, "submit", submit):
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{state.port}/api/storage/migrate-sd-ntfs",
                        headers={"X-Ally-Token": state.token, "Content-Type": "application/json"},
                        data=json.dumps({"drive_letter": "D", "confirm_token": "FORMAT-D-TO-NTFS", "dry_run": False, "async_job": True}).encode())
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        job_id = json.loads(resp.read())["job"]["job_id"]
                self.assertEqual(held, [None])
                deadline = time.monotonic() + 10
                while "Step 1 of 4" not in (state.job_manager.get(job_id).message or "") and time.monotonic() < deadline:
                    time.sleep(0.02)
                state.job_manager.cancel(job_id)
                while state.job_manager.get(job_id).status == "running" and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertEqual(state.job_manager.get(job_id).status, "cancelled")
            finally:
                server.shutdown()
                server.server_close()

    def test_the_page_archives_as_a_job_and_finds_it_again(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            cfg = CompanionConfig(mode="remote_ssh", host="192.168.1.45")
            server, state = create_server(port=0, cfg=cfg, transport_override=mock.Mock())
            Thread(target=server.serve_forever, daemon=True).start()
            go, used = Event(), []

            def fake(_t: Any, **kw: Any) -> dict[str, Any]:
                used.append(kw)
                kw["progress"].update(bytes_done=1, bytes_total=4, message="Copying")
                go.wait(20)
                return {"ok": True}

            def ask(path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
                req = urllib.request.Request(
                    f"http://127.0.0.1:{state.port}{path}", headers={"X-Ally-Token": state.token, "Content-Type": "application/json"},
                    data=json.dumps(body).encode() if body else None)
                with urllib.request.urlopen(req, timeout=60) as resp:
                    return json.loads(resp.read())

            try:
                for path, name, kind in (
                    ("/api/storage/archive", "preview_or_archive_steam_game", "steam_archive"),
                    ("/api/storage/restore-archive", "preview_or_restore_archived_game", "steam_restore_archive"),
                ):
                    go.clear()
                    with mock.patch(f"ally_companion.web.server.{name}", side_effect=fake):
                        job = ask(path, {"appid": "777", "dry_run": False, "async_job": True})["job"]
                        deadline = time.monotonic() + 10
                        while ask("/api/jobs")["jobs"][0]["progress_pct"] < 25 and time.monotonic() < deadline:
                            time.sleep(0.02)
                        seen = ask("/api/jobs")["jobs"][0]
                        self.assertEqual((seen["job_id"], seen["job_type"], seen["status"], seen["progress_pct"]), (job["job_id"], kind, "running", 25.0))
                        self.assertIsNotNone(state.lock_manager.current_lock())
                        go.set()
                        while state.lock_manager.current_lock() is not None and time.monotonic() < deadline:
                            time.sleep(0.02)
                    self.assertFalse(used[-1]["dry_run"])
                    self.assertIn(f'"{kind}"', ui.render_console_html("t").split("const LONG_JOBS")[1].split("]")[0])
            finally:
                go.set()
                server.shutdown()
                server.server_close()

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_the_banner_shows_the_amount_and_time_left(self) -> None:
        html = ui.render_console_html("t")
        start = html.index("let jobPace = null;")
        js = html[start:html.index("\n}\n", start) + 3] + """
const g = 1024 ** 3, j = (done, total = 40 * g) => ({job_id: "a", bytes_done: done, bytes_total: total});
console.log(JSON.stringify([jobAmountText(j(0), 0), jobAmountText(j(g), 0), jobAmountText(j(2 * g), 5000),
  jobAmountText(j(3 * g), 60000), jobAmountText(j(40 * g), 90000), jobAmountText(j(5, 10), 0),
  ...[["Step 1 of 4", 30, 0], ["Step 2 of 4", 1, 100000], ["Step 2 of 4", 3, 160000]].map(([message, n, at]) => jobAmountText({...j(n * g), message}, at))]));"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [
            "", "1.0 of 40.0 GiB", "2.0 of 40.0 GiB", "3.0 of 40.0 GiB · about 19 min left", "40.0 of 40.0 GiB", "",
            "30.0 of 40.0 GiB", "1.0 of 40.0 GiB", "3.0 of 40.0 GiB · about 19 min left in this step",
        ], out.stderr)


class PlainWordingTests(unittest.TestCase):
    """What a beginner reads must not need a dictionary, or name a button that is not there."""

    JARGON = re.compile(
        r"winget|TLS|ECDSA|SPKI|listener|opt-in|mesh|tailnet|WireGuard|RTCWAKE|wake timer|Wake Guard|Modern Standby"
        r"|loginusers|RememberPassword|TCP|provision|day\(s\)|\(s\)|%USERPROFILE%|\broot\b|\baudit\b|Workspace"
        r"|headroom|Optional Features|Back Up Now|(?-i:[A-Z]\w+\.[A-Z]\w+)",
        re.IGNORECASE,
    )

    def _check(self, texts: list[str]) -> None:
        for text in texts:
            with self.subTest(text=text):
                self.assertNotRegex(text, self.JARGON)

    def test_setup_cards(self) -> None:
        full = {
            "programs": {}, "environment": {"volumes": [{"letter": "D", "fs": "exFAT", "free_bytes": 1 << 38, "size_bytes": 1 << 39}]},
        }
        html = ui.render_console_html("t")
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            for snap in ({}, full):
                caps = capabilities.inspect_capabilities(None, CompanionConfig(), snapshot=snap)["capabilities"]
                texts = []
                for cap in caps.values():
                    self.assertEqual(cap["title"], capabilities.CAPABILITY_NAMES[cap["id"]])
                    texts += [cap["overview"], *cap["walkthrough_steps"]]
                    texts += [p[k] for p in cap["prerequisites"] for k in ("label", "detail")]
                    texts += [a[k] for a in cap["actions"] for k in ("label", "description")]
                self._check(texts)
            cfg = CompanionConfig()
            for cap_id, action in (("phone_companion", "enable_phone_companion"), ("mods", "enable_mods_workspace"), ("mods", "hide_capability")):
                out = capabilities.run_capability_setup_action(None, cfg, capability_id=cap_id, action_id=action)
                self._check([out["message"], out["next_step"]])
        for button in ("Turn On Phone Pairing", "Find My Saves", "Locate Existing Game Folder", "Turn On Mods",
                       "Install Only RetroArch", "I've Installed EmuDeck", "Add Games", "Check PC", "New Code",
                       "Check Status", "Tabs &amp; Features", "Stop It Waking in a Bag"):
            self.assertIn(button, html)

    def test_travel_check_and_battery_advice(self) -> None:
        good = {
            "now_epoch": 1_800_000_000, "battery_percent": 90, "on_ac": True, "pbutton_all_hibernate": True,
            "hibernate_available": True, "rtcwake_dc": 0, "active_wake_timers": [],
            "volumes": [{"letter": "C", "free_bytes": 100 << 30, "fs": "NTFS"}, {"letter": "D", "free_bytes": 9 << 30, "fs": "exFAT"}],
            "steam": {"steam_installed": True, "vdf_found": True, "user_count": 1, "most_recent_remember_password": True},
            "latest_backup_epoch": 1_800_000_000 - 3600, "active_downloads": [],
        }
        changes = [
            {}, {"battery_percent": 80}, {"battery_percent": 50, "on_ac": False}, {"battery_percent": 9}, {"battery_percent": None},
            {"hibernate_available": False}, {"hibernate_available": None}, {"pbutton_all_hibernate": False, "active_wake_timers": ["Update"]},
            {"pbutton_all_hibernate": None}, {"rtcwake_dc": 2, "active_wake_timers": ["Update"]}, {"rtcwake_dc": None},
            {"active_wake_timers": None}, {"volumes": []}, {"volumes": [{"letter": "C", "free_bytes": 1 << 30}]},
            {"volumes": [{"letter": "C", "free_bytes": 100 << 30}, {"letter": "D", "free_bytes": 1 << 20}]},
            {"steam": {}}, {"steam": {"steam_installed": True}}, {"steam": {"steam_installed": True, "vdf_found": True, "user_count": 1}},
            {"steam": {"steam_installed": True, "vdf_found": True, "user_count": 2, "any_remember_password": True}},
            {"latest_backup_epoch": 0}, {"latest_backup_epoch": 1_799_000_000}, {"rustdesk_running": True}, {"active_downloads": ["Halo"]},
        ]
        for change in changes:
            checks = travel.evaluate_travel_readiness({**good, **change})["checks"]
            self._check([c[k] for c in checks for k in ("title", "detail")])
        saves = next(c for c in travel.evaluate_travel_readiness(good)["checks"] if c["id"] == "save_backup_freshness")
        self.assertEqual(saves["detail"], "Your last backup was less than a day ago.")
        for hib in (True, False):
            for dc in (0, 2, None):
                for timers in (None, [], [{"is_windows_update": True}], [{"is_windows_update": False}]):
                    for every in (True, False, None):
                        for able in (True, False, None):
                            _, text = battery.evaluate_bag_safety(
                                power_button_hibernate=hib, rtcwake_dc_index=dc, wake_timers=timers,
                                all_schemes_rtcwake_disabled=every, hibernate_available=able,
                            )
                            self.assertNotRegex(text, self.JARGON)

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_an_app_that_is_already_off_is_not_offered_for_turning_off(self) -> None:
        html = ui.render_console_html("t")
        start = html.index("async function loadStartupApps(")
        js = "const els = {}; const document = {getElementById: (id) => (els[id] ??= {})}; const esc = String;" + """
const showBanner = (m) => { throw new Error(m); };
const api = async () => ({apps: [{name: "A", enabled: false, recommended_trim: true}, {name: "B", enabled: true, recommended_trim: true}]});
""" + html[start:html.index("\n}\n", start) + 3] + """
loadStartupApps().then(() => console.log(JSON.stringify(Object.values(els).map((e) => e.innerHTML || "").join("").split("</label>").map((t) => t.includes("OK to turn off")))));"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [False, True, False], out.stderr)

    def test_turning_on_phone_pairing_shows_in_preview_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            server, state = create_server(port=0, demo=True)
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                def ask(path: str, body: dict[str, str] | None = None) -> dict[str, Any]:
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{state.port}{path}", headers={"X-Ally-Token": state.token, "Content-Type": "application/json"},
                        data=json.dumps(body).encode() if body else None,
                    )
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        return json.loads(resp.read())

                ask("/api/capabilities/setup", {"capability_id": "phone_companion", "action_id": "enable_phone_companion"})
                caps = ask("/api/overview?refresh=1")["capabilities"]["capabilities"]
                self.assertEqual(caps["phone_companion"]["state"], "ready")
            finally:
                server.shutdown()
                server.server_close()


@unittest.skipUnless(shutil.which("node"), "needs Node")
class CaptureCountTests(unittest.TestCase):
    def test_the_count_is_what_the_handheld_has(self) -> None:
        html = ui.render_console_html("t")
        def cut(start: str) -> str:
            at = html.index(start)
            return html[at:html.index("\n}\n", at) + 3]
        js = cut("function fmtGib(") + cut("function mediaCountText(") + """
const one = {size_bytes: 1048576};
const totals = {total_count: 961, total_bytes: 1742490073, by_source: {game_bar: {count: 960, bytes: 1741441497}, steam: {count: 1, bytes: 1048576}}};
console.log(JSON.stringify([
  mediaCountText("all", Array(961).fill(one), totals), mediaCountText("all", Array(60).fill(one), totals),
  mediaCountText("steam", [one], totals), mediaCountText("windows_screenshots", [], totals), mediaCountText("all", [one], null),
]));"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [
            "961 captures (1.62 GiB)", "961 captures (1.62 GiB), newest 60 listed", "1 capture (1.0 MiB)",
            "No captures", "1 capture (1.0 MiB)",
        ], out.stderr)
        self.assertNotIn("/api/media?limit=60", html)


@unittest.skipUnless(shutil.which("node"), "needs Node")
class PreviewLoadingTests(unittest.TestCase):
    def test_a_screenful_is_one_request_and_leftovers_are_fetched_whole(self) -> None:
        html = ui.render_console_html("t")
        js = html[html.index("const THUMB_BATCH ="):html.index("const thumbObserver =")] + """
const asked = [], whole = [], thumbDataUrlCache = new Map();
const imgs = Array.from({length: 30}, (_, n) => ({dataset: {thumbId: "med_" + n}, parentElement: {}}));
const mediaItemsCache = imgs.map((i) => ({media_id: i.dataset.thumbId}));
let offline = false;
async function api(path) {
  const ids = path.split("ids=")[1].split(",");
  asked.push(ids.length);
  if (offline) throw new Error("offline");
  return {previews: Object.fromEntries(ids.filter((id) => id !== "med_5").map((id) => [id, "AAAA"]))};
}
async function hydrateMediaThumbnail(img, id) { if (!thumbDataUrlCache.has(id)) whole.push(id); }
(async () => {
  thumbQueue.push(...imgs);
  pumpThumbQueue();
  await new Promise((r) => setTimeout(r, 50));
  offline = true;
  thumbQueue.push({dataset: {thumbId: "med_new"}, parentElement: imgs[0].parentElement});
  pumpThumbQueue();
  await new Promise((r) => setTimeout(r, 50));
  console.log(JSON.stringify([asked, whole, thumbDataUrlCache.size, thumbsLoading, imgs[0].parentElement.textContent]));
})();"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [
            [12, 12, 6, 1], ["med_5"], 29, 0, "No preview. Open to view.",
        ], out.stderr)


@unittest.skipUnless(shutil.which("node"), "needs Node")
class CaptureDownloadTextTests(unittest.TestCase):
    def test_the_result_says_what_happened(self) -> None:
        html = ui.render_console_html("t")
        at = html.index("function captureResultText(")
        js = html[at:html.index("\n}\n", at) + 3] + """
console.log(JSON.stringify([
  {exported_count: 34, skipped_count: 1}, {exported_count: 0, skipped_count: 961}, {exported_count: 0, skipped_count: 0},
  {stopped: true, exported_count: 1}, {stopped: true}, {preview: true},
].map((r) => captureResultText({dest_dir: "Pics", ...r}))));"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [
            "Saved 34 captures to Pics. 1 was already there.",
            "Nothing new. All 961 are already in Pics.",
            "There is nothing to download.",
            "Stopped. Saved 1 capture to Pics. Choose Download again to get the rest.",
            "Stopped. Nothing was saved. Choose Download again to get the rest.",
            "Preview Mode: nothing was saved. With a handheld connected, this goes to your Pictures folder.",
        ], out.stderr)


class HeaderTests(unittest.TestCase):
    def test_warnings_are_on_the_first_page_only(self) -> None:
        html = ui.render_console_html("t")
        first, second = html.index('id="tab-overview"'), html.index('id="tab-storage"')
        self.assertTrue(first < html.index('id="headsUpBanner"') < second)
        self.assertRegex(html, r'id="overviewWakeBtn"[^>]* hidden')  # until the handheld turns out to be asleep

    @unittest.skipUnless(shutil.which("node"), "needs Node")
    def test_the_header_says_each_thing_once(self) -> None:
        html = ui.render_console_html("t")
        at = html.index("function headerExtras(")
        js = html[at:html.index("\n}\n", at) + 3] + """
const show = (devices, state, label) => {
  const out = headerExtras({config: {devices}, sync_status: {state, label}});
  return Object.keys(out).filter((k) => out[k]).join("+");
};
console.log(JSON.stringify([
  show([{}, {}], "connected", "Connected"), show([{}], "connected", "Connected"), show([], "disconnected", "Not Connected"),
  show([{}, {}], "offline_cached", "Showing last visit"), show([{}], "synced", "Synced"),
]));"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), ["menu", "model", "model", "menu+sync", "model+sync"], out.stderr)


@unittest.skipUnless(shutil.which("node"), "needs Node")
class SetupButtonTests(unittest.TestCase):
    def test_the_button_keeps_the_label_the_refresh_gave_it(self) -> None:
        html = ui.render_console_html("t")
        at = html.index("async function executeCapabilitySetup(")
        js = """
let fail = false; const said = [];
const btn = {disabled: false, innerHTML: "Turn On"};
const document = {getElementById: () => null}; const showBanner = () => {}; const getCapState = () => "";
const api = async () => { said.push(btn.innerHTML.includes("Working")); if (fail) throw new Error("no"); return {}; };
const refreshAll = async () => { btn.innerHTML = "Turn Off"; };
""" + html[at:html.index("\n}\n", at) + 3] + """
(async () => {
  await executeCapabilitySetup("mods", "x", {}, btn); said.push(btn.innerHTML, btn.disabled);
  fail = true; await executeCapabilitySetup("mods", "x", {}, btn).catch(() => {}); said.push(btn.innerHTML, btn.disabled);
  console.log(JSON.stringify(said));
})();
"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertEqual(json.loads(out.stdout or "null"), [True, "Turn Off", False, True, "Turn Off", False], out.stderr)


class CloseWindowQuitsTests(unittest.TestCase):
    def _run(self, closed: list[bool], busy: list[bool]) -> tuple[int, int]:
        """Return how often the browser was ended, and how many checks that took."""
        proc = mock.Mock()
        checks = 0

        def poll():
            nonlocal checks
            checks += 1
            return 0 if checks > len(closed) else None

        proc.poll.side_effect = poll
        states, answers = iter(closed), iter(busy)
        native_window.quit_when_window_closes(
            proc, window_is_closed=lambda: next(states), is_busy=lambda: next(answers, False), poll_seconds=0
        )
        return proc.terminate.call_count, checks

    def test_quits_after_the_window_is_closed_but_not_on_reload(self) -> None:
        self.assertEqual(self._run([False, False, True, True, True, True], []), (1, 5))
        self.assertEqual(self._run([False, True, True, False, True, False], [])[0], 0)

    def test_work_in_progress_finishes_first(self) -> None:
        self.assertEqual(self._run([True] * 8, [True, True, False]), (1, 5))

    def test_pages_are_counted_and_starting_up_is_not_closed(self) -> None:
        with tempfile.TemporaryDirectory() as td, mock.patch.dict("os.environ", {"ALLY_COMPANION_CONFIG_DIR": td}):
            server, state = create_server(port=0, demo=True)
            server.server_close()
        self.assertFalse(state.all_pages_closed())
        state.note_page("a", is_open=True)
        state.note_page("b", is_open=True)
        state.note_page("a", is_open=False)
        self.assertFalse(state.all_pages_closed())
        state.note_page("b", is_open=False)
        self.assertTrue(state.all_pages_closed())


class OwnWindowTests(unittest.TestCase):
    def test_closing_waits_for_work_and_then_quits(self) -> None:
        window, busy = mock.Mock(), [True]
        closed = Event()
        window.destroy.side_effect = closed.set
        keeper = native_window._WindowKeeper(window, lambda: busy[0], poll_seconds=0.01)
        self.assertFalse(keeper.on_closing())
        window.hide.assert_called_once()
        self.assertFalse(closed.wait(0.1))
        busy[0] = False
        self.assertTrue(closed.wait(2))
        self.assertTrue(keeper.on_closing())

    def test_reopening_while_work_finishes_keeps_the_window(self) -> None:
        window, busy = mock.Mock(), [True]
        keeper = native_window._WindowKeeper(window, lambda: busy[0], poll_seconds=0.05)
        keeper.on_closing()
        with mock.patch.object(native_window.sys, "platform", "linux"):
            keeper.show()
        busy[0] = False
        time.sleep(0.2)
        window.destroy.assert_not_called()

    @unittest.skipUnless(sys.platform == "darwin", "the second-launch check is used on macOS only")
    def test_a_second_launch_brings_the_first_forward(self) -> None:
        # The system's own temporary folder is too long a path for this kind of socket.
        with tempfile.TemporaryDirectory(dir="/tmp") as td, mock.patch.dict(
            "os.environ", {"ALLY_COMPANION_CONFIG_DIR": td}
        ):
            self.assertFalse(native_window.show_running_app())
            shown = Event()
            listener = native_window._listen_for_show(shown.set)
            self.assertIsNotNone(listener)
            try:
                self.assertEqual((Path(td) / "app.sock").stat().st_mode & 0o077, 0)
                self.assertTrue(native_window.show_running_app())
                self.assertTrue(shown.is_set())
            finally:
                listener.close()

    def test_a_window_that_cannot_open_falls_back_to_a_working_browser_window(self) -> None:
        class WebViewException(Exception):  # pywebview's own error is not a RuntimeError either
            pass

        broken = types.ModuleType("webview")
        broken.settings = {}
        broken.create_window = mock.Mock()
        broken.start = mock.Mock(side_effect=WebViewException("no web view here"))
        answers: list[int] = []

        def browser(url, **_size):
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor())
            with opener.open(url, timeout=60) as res:
                answers.append(res.status)
            Thread(target=server.shutdown, daemon=True).start()

        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            "os.environ", {"ALLY_COMPANION_CONFIG_DIR": td}
        ), mock.patch.dict(sys.modules, {"webview": broken}), mock.patch.object(
            native_window, "has_pywebview", return_value=True
        ), mock.patch.object(native_window, "open_browser_app_window", side_effect=browser), mock.patch.object(
            native_window, "_bring_back_on_dock_click"
        ), mock.patch.object(native_window, "_use_app_name_on_macos"), mock.patch("sys.stderr"):
            server, state = create_server(port=0, demo=True)
            self.assertEqual(native_window.launch_native_or_app_window(state.mint_launch_url(), server=server), 0)
        self.assertEqual(answers, [200])

    @unittest.skipUnless(
        sys.platform == "darwin" and native_window.has_pywebview(), "needs macOS with pywebview installed"
    )
    def test_clicking_the_dock_icon_brings_a_hidden_window_back(self) -> None:
        from webview.platforms import cocoa

        show = mock.Mock()
        native_window._bring_back_on_dock_click(show)
        delegate = cocoa.BrowserView.AppDelegate.alloc().init()
        self.assertTrue(delegate.respondsToSelector_(b"applicationShouldHandleReopen:hasVisibleWindows:"))
        delegate.applicationShouldHandleReopen_hasVisibleWindows_(None, False)
        show.assert_called_once()

    def test_mac_app_prefers_the_python_that_can_open_its_own_window(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            made = macos_app.build_macos_app_bundle(td)
            launcher = Path(made["launcher_path"]).read_text(encoding="utf-8")
        self.assertLess(launcher.index("find_spec('webview')"), launcher.index("/opt/homebrew/bin/python3"))


@unittest.skipUnless(shutil.which("node"), "needs Node")
class NothingReadYetTests(unittest.TestCase):
    """Before a handheld has been read, the page must not say what is or isn't installed on it."""

    def _cards(self, **overview: Any) -> dict[str, str]:
        page = ui.render_console_html("t")
        start = page.index("function renderPrereqPills")
        code = page[start:page.index("async function executeCapabilitySetup")]
        start = page.index("function renderCapabilitiesAndTabs")
        code += page[start:page.index("/* --- Games Table", start)]
        caps = inspect_capabilities(None, CompanionConfig(), snapshot={})
        js = """
const esc = (v) => String(v); const els = {}; const switchTab = () => {};
const el = () => ({dataset: {}, innerHTML: "", getAttribute: () => "", addEventListener() {}, querySelector: () => ({outerHTML: ""})});
const document = {getElementById: (id) => els[id] ||= el(), querySelectorAll: () => []};
""" + code + "\nconst data = " + json.dumps({"capabilities": caps, **overview}) + """;
renderCapabilitiesAndTabs(data);
console.log(JSON.stringify({streaming: els["capSetup-streaming"].innerHTML, saves: els["capSetup-saves"].innerHTML, tabs: els.visibleTabsListBox.innerHTML}));"""
        out = subprocess.run(["node", "-"], input=js, capture_output=True, encoding="utf-8", timeout=30, check=False)
        self.assertTrue(out.stdout, out.stderr)
        return json.loads(out.stdout)

    def test_a_new_user_is_sent_to_the_wizard_not_told_what_is_missing(self) -> None:
        got = self._cards(mode="remote_ssh", config={"host": ""}, connection={"ok": False}, is_offline_cache=False)
        for card in (got["streaming"], got["saves"]):
            self.assertNotIn("installed yet", card)
            self.assertNotIn("data-cap-action", card)
            self.assertIn("Open Setup Wizard", card)
        self.assertIn("Not checked yet", got["tabs"])

    def test_a_sleeping_handheld_that_was_never_read_is_to_be_woken(self) -> None:
        got = self._cards(mode="remote_ssh", config={"host": "192.0.2.1"}, connection={"ok": False}, is_offline_cache=False)
        self.assertIn("Wake it up, then choose Refresh. If that does not help, the Overview tab says what to check.", got["streaming"])
        self.assertNotIn("installed yet", got["streaming"])

    def test_what_is_missing_shows_once_the_handheld_was_read(self) -> None:
        for state in ({"connection": {"ok": True}, "is_offline_cache": False}, {"connection": {"ok": False}, "is_offline_cache": True}):
            got = self._cards(mode="remote_ssh", config={"host": "192.0.2.1"}, **state)
            self.assertIn('data-cap-action="install_moonlight"', got["streaming"])
            self.assertIn("Not set up", got["tabs"])


class PlainAnswersOnAnyWindowsComputerTests(unittest.TestCase):
    """Found by running the app in handheld-only mode on an ordinary Windows computer."""

    def test_travel_check_names_the_game_that_is_downloading(self) -> None:
        for manifest, shown in (('"AppState" { "appid" "620" "name" "Portal 2" }', "Portal 2"), ("", "Steam Update")):
            with self.subTest(shown=shown), tempfile.TemporaryDirectory() as tmp:
                apps = Path(tmp) / "steamapps"
                (apps / "downloading" / "620" / "part").mkdir(parents=True)
                if manifest:
                    (apps / "appmanifest_620.acf").write_text(manifest, encoding="utf-8")
                env: dict = {}
                with mock.patch.dict(os.environ, {"ALLY_STEAM_PATH": tmp, "ALLY_TRAVEL_SIM_JSON": "{}"}):
                    exec(travel._TRAVEL_PROBE_REMOTE_SNIPPET, env)  # noqa: S102
                    fn = env["probe_travel_readiness"]
                    found = fn(tmp)["active_downloads"]
                self.assertEqual(found, [shown])

    DRIVES = (
        {"letter": "C", "fs": "NTFS", "free_bytes": 150 << 30, "total_bytes": 900 << 30, "drive_type": 3},
        {"letter": "D", "fs": "NTFS", "free_bytes": 60 << 30, "total_bytes": 900 << 30, "drive_type": 3},
    )

    def test_setup_names_the_folder_that_backups_are_written_to(self) -> None:
        from ally_companion.discovery.paths import choose_backup_root
        from ally_companion.features.capabilities import inspect_capabilities
        from ally_companion.features.saves import _saves_backup_dir

        profile = r"C:\Users\Player"
        for drives, chosen in ((self.DRIVES, ""), (self.DRIVES[:1], ""), (self.DRIVES, r"D:\My Backups")):
            with self.subTest(drives=len(drives), chosen=chosen):
                used = _saves_backup_dir(choose_backup_root(drives, user_profile=profile, preferred_data_root=chosen))
                snap = {"environment": {"volumes": list(drives), "user_profile": profile}}
                cap = inspect_capabilities(None, CompanionConfig(data_root=chosen), snapshot=snap)["capabilities"]["saves"]
                shown = next(p["detail"] for p in cap["prerequisites"] if p["id"] == "save_vault")
                self.assertEqual(shown, f"Backups go to {used}.")
                self.assertIn(used, " ".join(cap["walkthrough_steps"]))

    def test_google_drive_is_not_picked_for_backups(self) -> None:
        from ally_companion.discovery.paths import choose_backup_root

        cloud = {"letter": "G", "label": "Google Drive", "free_bytes": 150 << 30, "total_bytes": 900 << 30, "drive_type": 3}
        profile = r"C:\Users\Player"
        self.assertEqual(choose_backup_root([self.DRIVES[0], cloud], user_profile=profile), profile + r"\AllyCompanion")
        self.assertEqual(choose_backup_root([cloud, self.DRIVES[1]], user_profile=profile), r"D:\AllyCompanion")

    def test_startup_apps_with_a_code_for_a_name_show_the_program(self) -> None:
        from ally_companion.features.startup import classify_startup_entry

        chrome = r'"C:\Program Files\Google\Chrome\Application\chrome.exe" --type=service'
        for name in ("0123456789ABCDEF0123456789ABCDEF01234567._service_run", "GoogleChromeAutoLaunch_0123456789ABCDEF0123456789ABCDEF"):
            self.assertEqual(classify_startup_entry(name, chrome)["display_name"], "Google Chrome")
        self.assertEqual(classify_startup_entry("LogiBolt", r"C:\Logi\LogiBolt.exe")["display_name"], "LogiBolt")


class AntiCheatEverywhereTests(unittest.TestCase):
    """Mods in a game with anti-cheat can get an account banned, so every way of looking must find it."""

    PLACES = (
        "PortalWars/Plugins/EQU8/equ8.cfg",
        "Game/Binaries/Win64/EasyAntiCheat/EasyAntiCheat_EOS.exe",
        "Content/Game/Binaries/WinGDK/EasyAntiCheat/EasyAntiCheat_EOS.exe",
        "EAAntiCheat.GameServiceLauncher.exe",
        "BattlEye/BEService_x64.exe",
    )

    def test_every_check_finds_it_where_games_keep_it(self) -> None:
        from ally_companion.features.mods import discovery
        from ally_companion.features.mods.engines import _probe_remote_mod_context

        for place in (*self.PLACES, "Game/Binaries/Win64/Game.exe", "Content/audio/ricochet.xnb"):
            with self.subTest(place=place), tempfile.TemporaryDirectory() as tmp:
                file = Path(tmp) / "Shooter" / place
                file.parent.mkdir(parents=True)
                file.write_bytes(b"x")
                game, tx, expected = str(Path(tmp) / "Shooter"), _TempHandheldTransport(), place in self.PLACES
                self.assertIs(discovery.detect_anticheat_binaries_in_dir(game), expected)
                self.assertEqual(discovery._probe_remote_dirs_for_anticheat(tx, [game]), {game: "found" if expected else "none"})
                self.assertIs(_probe_remote_mod_context(tx, game, "generic", for_change=True)[1], expected)

    def test_setup_cards_count_games_from_every_store(self) -> None:
        from ally_companion.features.capabilities import inspect_capabilities

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "XboxGames"
            for name in ("Pentiment", "Shooter"):
                (root / name / "Content").mkdir(parents=True)
                (root / name / "Content" / "MicrosoftGame.config").write_text("<Game/>", encoding="utf-8")
            (root / "Shooter" / "Content" / "EasyAntiCheat").mkdir()

            class OnlyXboxGames(_TempHandheldTransport):
                def run_python(self, script: str, timeout: int = 60) -> CommandResult:
                    scan = "def scan_installed_games("
                    return super().run_python(script.replace(scan, f"libs, xbox_roots = [], [{str(root)!r}]\n{scan}"), timeout)

            cap = inspect_capabilities(OnlyXboxGames(), CompanionConfig())["capabilities"]["mods"]
        self.assertEqual(cap["prerequisites"][0]["detail"], "Games found that can have mods: 1.")


class NoHandheldYetTests(unittest.TestCase):
    """Buttons pressed before setup must say what to do, not name an empty setting."""

    def test_every_page_sends_a_new_user_to_the_wizard(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            server, state = create_server(port=0, demo=False, cfg=CompanionConfig(mode="remote_ssh", host=""))
            Thread(target=server.serve_forever, daemon=True).start()
            try:
                for path in (
                    "/api/battery", "/api/startup", "/api/rescue/processes", "/api/media", "/api/travel",
                    "/api/transfer/list?root_id=inbox",
                ):
                    with self.subTest(path=path):
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{state.port}{path}", headers={"X-Ally-Token": state.token}
                        )
                        with self.assertRaises(urllib.error.HTTPError) as caught:
                            urllib.request.urlopen(req, timeout=60)
                        self.assertEqual(
                            json.loads(caught.exception.read())["error"], "No handheld is set up yet. Open Setup Wizard to add it."
                        )
            finally:
                server.shutdown()
                server.server_close()


HELP_ROOT = Path(__file__).resolve().parents[1]


class HelpPageTests(unittest.TestCase):
    """The Guides & Help page must answer the first questions people have, and name only what the app shows."""

    NAMES = (
        "Update Ready", "Get Updates", "Check for a New Version", "Update Now",
        "Setup Wizard", "This is my handheld", "Connect It to My Computer", "This is my computer", "Use It on Its Own", "Other ways to connect", "Update on Handheld", "Tabs & Features",
        "Pair Mobile Phone", "Turn On Phone Pairing", "Use It Away From Home", "Cold Archive", "Restore to C:",
        "Finish Restoring Card", "Download All", "Game Info", "Travel & Flight Check", "Unstick Frozen Game",
        "Close Gracefully", "Force Close", "Stop It Waking in a Bag", "Restore Original Startup Apps",
        "Restore Saved Power Settings", "Find My Saves", "Copy to This Computer", "Sync Now", "Setup Guide", "Find Mods",
        "Profiles & Undo", "Add Games", "System Files", "Technical details and removing remote access",
    )

    def setUp(self) -> None:
        from ally_companion.docs.guide_content import get_help_reference
        from ally_companion.web.ui import render_console_html

        self.answers = {i["question"]: i["answer"] for s in get_help_reference() for i in s["items"]}
        page = render_console_html("t")
        start = page.index('<section id="tab-help"')
        self.app = html.unescape(page[:start] + page[page.index("</section>", start):])

    def test_every_name_in_the_help_exists_in_the_app(self) -> None:
        help_text = " ".join([*self.answers, *self.answers.values()])
        launchers = {p.stem for p in (HELP_ROOT / "launchers").iterdir()}
        for name in self.NAMES:
            with self.subTest(name=name):
                self.assertIn(name, help_text)
                self.assertTrue(name in self.app or name in launchers, f"the app has no {name!r}")

    def test_cloud_labels_are_explained_with_the_words_on_the_saves_page(self) -> None:
        from ally_companion.features import save_picker

        labels = set(re.findall(r'"label": "([^"]*(?:[Cc]loud)[^"]*)"', Path(save_picker.__file__).read_text(encoding="utf-8")))
        self.assertGreaterEqual(len(labels), 5)
        for label in labels:
            self.assertIn(label, self.answers["Which of my saves are already online?"])

    def test_the_line_that_removes_remote_access_works_from_any_folder(self) -> None:
        line = re.search(r'<code id="removeRemoteLine"[^>]*>(.*?)</code>', self.app, flags=re.DOTALL).group(1)
        guide = (HELP_ROOT / "docs" / "TROUBLESHOOTING.md").read_text(encoding="utf-8")
        self.assertIn(line, guide)
        self.assertIn("$env:LOCALAPPDATA", line)


if __name__ == "__main__":
    unittest.main()
