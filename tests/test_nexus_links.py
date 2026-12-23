"""Mod Manager Download links from Nexus Mods: they must reach the Mods page, and never leak their token."""

from __future__ import annotations

import io
import json
import os
import stat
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

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from ally_companion import __main__ as cli
from ally_companion import app_command, macos_app
from ally_companion.config import CompanionConfig
from ally_companion.features import capabilities
from ally_companion.features.mods import nexus_links
from ally_companion.features.mods.sources import stage_nxm_uri
from ally_companion.jobs import JobCancelledError
from ally_companion.safety import SafetyViolationError
from ally_companion.transport.base import CommandResult
from ally_companion.transport.local_windows import LocalWindowsTransport
from ally_companion.transport.ssh import SshTransport
from ally_companion.web import native_window
from ally_companion.web import server as web_server

LATER = 4_000_000_000
LINK = f"nxm://stardewvalley/mods/2400/files/77?key=one-time-token&expires={LATER}&user_id=5"
LINK_ID = "stardewvalley-2400-77"


def _zip_bytes() -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("SomeMod/manifest.json", '{"Name": "Some Mod", "UniqueID": "a.b", "Version": "1.0"}')
    return buf.getvalue()


class FakeNexus:
    """Answers like api.nexusmods.com and its file server, and remembers what it was asked."""

    def __init__(self) -> None:
        self.data = _zip_bytes()
        self.info = {"file_name": "Some Mod-77.zip", "size_in_bytes": len(self.data)}
        self.places = [{"URI": "https://files.example/some mod.zip?sig=abc"}]
        self.final_url = ""
        self.error = 0
        self.asked: list[urllib.request.Request] = []

    def urlopen(self, req: urllib.request.Request, timeout: float = 0) -> io.BytesIO:
        self.asked.append(req)
        if self.error and "download_link" in req.full_url:
            raise urllib.error.HTTPError(req.full_url, self.error, "no", {}, io.BytesIO(b""))
        if "download_link" in req.full_url:
            body = json.dumps(self.places).encode()
        elif req.host == "api.nexusmods.com":
            body = json.dumps(self.info).encode()
        else:
            body = self.data
        resp = io.BytesIO(body)
        resp.geturl = lambda: self.final_url or req.full_url  # type: ignore[attr-defined]
        return resp


class NexusLinkTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = self.root / "cfg"
        self.out = self.root / "out"
        self.out.mkdir()
        self.nexus = FakeNexus()
        for patch in (
            mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.cfg)}),
            mock.patch("ally_companion.features.mods.sources.urllib.request.urlopen", self.nexus.urlopen),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def _download(self, **kw) -> Path:
        return nexus_links.download_link(LINK_ID, "my-key", self.out, **{"max_bytes": 10_000_000, **kw})

    def test_a_waiting_link_is_listed_without_its_token(self) -> None:
        self.assertEqual(nexus_links.waiting_links(), [])
        stage_nxm_uri(LINK)
        stage_nxm_uri("nxm://cyberpunk2077/mods/1/files/2?key=old&expires=1000")
        rows = nexus_links.waiting_links()
        self.assertEqual([(r["id"], r["expired"]) for r in rows], [("cyberpunk2077-1-2", True), (LINK_ID, False)])
        self.assertNotIn("one-time-token", json.dumps(rows))
        nexus_links.remove_link("cyberpunk2077-1-2")
        self.assertEqual([r["id"] for r in nexus_links.waiting_links()], [LINK_ID])
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE((self.cfg / "nxm_queue.json").stat().st_mode), 0o600)

    def test_a_damaged_list_does_not_break_the_page(self) -> None:
        self.cfg.mkdir()
        for text in ("not json", '{"a": 1}', '[1, {"uri": "https://x"}, {}]'):
            (self.cfg / "nxm_queue.json").write_text(text, encoding="utf-8")
            self.assertEqual(nexus_links.waiting_links(), [])

    def test_the_file_is_downloaded_and_the_key_stays_with_nexus(self) -> None:
        stage_nxm_uri(LINK)
        seen: list[tuple[int, int]] = []
        path = self._download(on_progress=lambda done, total: seen.append((done, total)))
        self.assertEqual((path.name, path.read_bytes()), ("Some Mod-77.zip", self.nexus.data))
        self.assertEqual(seen[-1], (len(self.nexus.data), len(self.nexus.data)))
        _info, link, file = self.nexus.asked
        self.assertIn("key=one-time-token", link.full_url)
        self.assertEqual(link.get_header("Apikey"), "my-key")
        self.assertEqual(file.full_url, "https://files.example/some%20mod.zip?sig=abc")
        self.assertNotIn("my-key", str(file.headers))

    def test_problems_are_explained_and_leave_no_file(self) -> None:
        stage_nxm_uri(LINK)
        good = len(self.nexus.data)

        def stop(_done: int, _total: int) -> None:
            raise JobCancelledError("stop")

        cases = (
            ({"error": 403}, {}, SafetyViolationError, "expired"),
            ({"error": 429}, {}, SafetyViolationError, "in an hour"),
            ({"info": {"file_name": "a.rar", "size_in_bytes": good}}, {}, SafetyViolationError, "not a .zip or .7z"),
            ({"info": {"file_name": "../a.zip", "size_in_bytes": good}}, {}, SafetyViolationError, "Unsafe"),
            ({"info": {"file_name": "a.zip", "size_in_bytes": good + 1}}, {}, SafetyViolationError, "before it finished"),
            ({"places": [{"URI": "http://files.example/a.zip"}]}, {}, SafetyViolationError, "did not give"),
            ({"final_url": "http://files.example/a.zip"}, {}, SafetyViolationError, "not secure"),
            ({"info": {"file_name": "a.zip"}}, {"max_bytes": 5}, SafetyViolationError, "too large"),
            ({}, {"on_progress": stop}, JobCancelledError, "stop"),
        )
        for change, kw, error, words in cases:
            with self.subTest(words=words):
                before = dict(vars(self.nexus))
                vars(self.nexus).update(change)
                with self.assertRaisesRegex(error, words):
                    self._download(**kw)
                vars(self.nexus).update(before)
                self.assertEqual(list(self.out.iterdir()), [])

    def test_an_expired_link_or_missing_key_is_not_sent_to_nexus(self) -> None:
        stage_nxm_uri(LINK)
        with self.assertRaisesRegex(SafetyViolationError, "Save your Nexus Mods key"):
            nexus_links.download_link(LINK_ID, "", self.out, max_bytes=10)
        with (
            mock.patch.object(nexus_links.time, "time", return_value=LATER + 1),
            self.assertRaisesRegex(SafetyViolationError, "expired"),
        ):
            self._download()
        self.assertEqual(self.nexus.asked, [])

    def test_the_mac_app_does_not_claim_links_it_cannot_read(self) -> None:
        # Nothing in the app receives a link from macOS. The helper app does, and it runs "nxm --show".
        import plistlib

        out = macos_app.build_macos_app_bundle(self.root / "apps", repo_root=REPO_ROOT)
        self.assertNotIn("nxm", str(plistlib.loads(Path(out["plist_path"]).read_bytes())))

    def test_a_link_brings_the_app_forward_or_opens_it(self) -> None:
        for platform in ("darwin", "win32"):
            for is_running in (True, False):
                with (
                    self.subTest(platform=platform, is_running=is_running),
                    mock.patch.object(native_window.sys, "platform", platform),
                    mock.patch.object(native_window, "show_running_app", return_value=is_running),
                    mock.patch.object(native_window, "_show_windows_app_window", return_value=is_running),
                    mock.patch.object(native_window, "open_installed_app") as opened_mac,
                    mock.patch.object(native_window.subprocess, "Popen") as opened_windows,
                    mock.patch("sys.stdout", io.StringIO()),
                ):
                    self.assertEqual(cli.main(["nxm", "--show", LINK]), 0)
                    self.assertEqual(opened_mac.called, platform == "darwin" and not is_running)
                    self.assertEqual(opened_windows.called, platform == "win32" and not is_running)
                    if opened_windows.called:
                        self.assertEqual(opened_windows.call_args.args[0][-2:], ["web", "--app"])
        self.assertEqual([r["id"] for r in nexus_links.waiting_links()], [LINK_ID])

    @unittest.skipUnless(os.name == "nt", "looks through real Windows windows")
    def test_looking_for_the_app_window_works_when_it_is_not_open(self) -> None:
        self.assertFalse(native_window._show_windows_app_window("No window has this title 7f3a"))

    def test_the_mods_page_can_download_check_and_forget_a_link(self) -> None:
        stage_nxm_uri(LINK)
        server, state = web_server.create_server(
            port=0,
            cfg=CompanionConfig(mode="remote_ssh", host="handheld", nexus_api_key="my-key"),
            ssh_dir=self.root / "ssh",
            transport_override=mock.Mock(),
        )
        for clean in (state.cleanup, server.server_close, server.shutdown):
            self.addCleanup(clean)
        threading.Thread(target=server.serve_forever, daemon=True).start()

        import http.client

        def ask(path: str, body: dict | None = None) -> dict:
            conn = http.client.HTTPConnection("127.0.0.1", state.port, timeout=60)
            conn.request(
                "GET" if body is None else "POST", path, None if body is None else json.dumps(body),
                {"Origin": f"http://127.0.0.1:{state.port}", "X-Ally-Token": state.token, "Content-Type": "application/json"},
            )
            return json.loads(conn.getresponse().read())

        def finish(body: dict) -> dict:
            job_id = ask("/api/mods/nexus-links/download", body)["job"]["job_id"]
            for _ in range(200):
                job = next(j for j in ask("/api/jobs")["jobs"] if j["job_id"] == job_id)
                if job["status"] in ("completed", "failed"):
                    return job
                time.sleep(0.03)
            self.fail("the download never finished")

        listed = ask("/api/mods/nexus-links")
        self.assertEqual(([r["id"] for r in listed["links"]], listed["has_key"]), ([LINK_ID], True))
        self.assertNotIn("one-time-token", json.dumps(listed))

        game = {"id": LINK_ID, "game_id": "413150", "game_name": "Stardew Valley", "install_dir": "C:\\SDV", "adapter": "smapi"}
        preview = {"mod_name": "Some Mod", "file_count": 1}
        with mock.patch.object(web_server, "install_mod_via_transport", return_value=preview) as check:
            job = finish(game)
        self.assertEqual((job["status"], job["result"]["mod_name"]), ("completed", "Some Mod"), job)
        self.assertTrue(check.call_args.kwargs["dry_run"])
        self.assertEqual(check.call_args.kwargs["install_dir"], "C:\\SDV")
        kept = state.get_staged_mod(job["result"]["stage_id"])
        self.assertEqual(kept.read_bytes(), self.nexus.data)

        # A file the game check refuses is thrown away, and the link stays for another try.
        with mock.patch.object(web_server, "install_mod_via_transport", side_effect=SafetyViolationError("locked game")):
            job = finish(game)
        self.assertEqual((job["status"], "locked game" in job["error"]), ("failed", True), job)
        self.assertEqual(list(state.get_staging_root().iterdir()), [kept.parent])
        self.assertEqual(len(ask("/api/mods/nexus-links")["links"]), 1)
        ask("/api/mods/nexus-links/remove", {"id": LINK_ID})
        self.assertEqual(ask("/api/mods/nexus-links")["links"], [])


class _Paired(SshTransport):
    """A paired handheld that remembers the scripts it was asked to run."""

    def __init__(self, ok: bool = True) -> None:
        super().__init__("handheld")
        self.ok, self.scripts = ok, []

    def run_powershell(self, script: str, timeout: int = 30) -> CommandResult:
        self.scripts.append(script)
        return CommandResult(0, '{"ok": true}', "") if self.ok else CommandResult(255, "", "asleep")


class TurnOnLinksTests(unittest.TestCase):
    def _turn(self, transport, this_pc, **params):
        cfg = CompanionConfig(mode="remote_ssh", host="handheld")
        with (
            mock.patch.object(capabilities.sys, "platform", "win32"),
            mock.patch.object(capabilities, "_this_windows_pc", return_value=this_pc),
            mock.patch.object(capabilities, "inspect_capabilities", return_value={"capabilities": {"mods": {}}}),
        ):
            out = capabilities.run_capability_setup_action(
                transport, cfg, capability_id="mods", action_id="register_nxm_bridge", params=params
            )
        return out["message"], cfg.nxm_handler_registered

    def test_a_paired_pc_is_set_up_itself_and_not_only_the_handheld(self) -> None:
        for handheld, places in ((_Paired(), "this PC and the handheld."), (_Paired(ok=False), "this PC."), (None, "this PC.")):
            with self.subTest(places=places):
                pc = _Paired()
                message, is_on = self._turn(handheld, pc)
                self.assertTrue(message.endswith(f"in Ally Companion on {places}"), message)
                self.assertTrue(is_on)
                self.assertIn(capabilities._nxm_command().replace("'", "''"), pc.scripts[0])
        # The PC's own folders mean nothing on the handheld.
        handheld = _Paired()
        self._turn(handheld, _Paired())
        self.assertNotIn(app_command.own_command()[0], handheld.scripts[0])

    def test_a_refusal_on_this_pc_is_reported(self) -> None:
        with self.assertRaisesRegex(SafetyViolationError, "asleep"):
            self._turn(_Paired(), _Paired(ok=False))

    def test_a_stand_in_handheld_never_changes_this_pc(self) -> None:
        pc = _Paired()
        fake = mock.Mock(mode_name="remote_ssh")
        fake.run_powershell.return_value = CommandResult(0, "{}", "")
        self._turn(fake, pc)
        self.assertEqual(pc.scripts, [])

    def test_the_command_fits_how_the_app_was_installed(self) -> None:
        with (
            mock.patch.object(sys, "frozen", True, create=True),
            mock.patch.object(sys, "executable", r"C:\Program Files\Ally Companion\AllyCompanion.exe"),
        ):
            self.assertEqual(
                capabilities._nxm_command(), r'"C:\Program Files\Ally Companion\AllyCompanion.exe" nxm --show "%1"'
            )
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("python.exe", "pythonw.exe"):
                (Path(tmp) / name).touch()
            with mock.patch.object(sys, "executable", str(Path(tmp) / "python.exe")):
                program, script = app_command.own_command()
        self.assertEqual(Path(program).name, "pythonw.exe")  # no black window flashes up
        self.assertTrue(Path(script).is_file())

    def test_preview_mode_changes_nothing_on_this_computer(self) -> None:
        import http.client

        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": tmp}):
            server, state = web_server.create_server(port=0, demo=True, ssh_dir=Path(tmp) / "ssh")
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                with mock.patch.object(web_server, "run_capability_setup_action") as real:
                    conn = http.client.HTTPConnection("127.0.0.1", state.port, timeout=60)
                    conn.request(
                        "POST", "/api/capabilities/setup",
                        json.dumps({"capability_id": "mods", "action_id": "register_nxm_bridge"}),
                        {"Origin": f"http://127.0.0.1:{state.port}", "X-Ally-Token": state.token, "Content-Type": "application/json"},
                    )
                    self.assertIn("does not change", json.loads(conn.getresponse().read())["message"])
                real.assert_not_called()
            finally:
                server.shutdown()
                server.server_close()
                state.cleanup()

    @unittest.skipUnless(os.name == "nt", "runs the script in Windows PowerShell")
    def test_the_windows_script_against_a_pretend_registry(self) -> None:
        # Functions win over cmdlets, so every registry call below reaches the table in memory instead.
        pretend = r"""
$R = @{}
function K($p) { $p.TrimEnd('\').ToLower() }
function Test-Path { param($Path) if ($Path -like 'HKCU:*') { $R.ContainsKey((K $Path)) } else { Microsoft.PowerShell.Management\Test-Path $Path } }
function New-Item { param($Path, [switch]$Force) $R[(K $Path)] = @{} ; $Path }
function Get-ItemProperty { param($Path, $ErrorAction) if ($R.ContainsKey((K $Path))) { [pscustomobject]$R[(K $Path)] } }
function Set-ItemProperty { param($Path, $Name, $Value) $R[(K $Path)][$Name] = $Value }
function New-ItemProperty { param($Path, $Name, $Value, $PropertyType, [switch]$Force) $R[(K $Path)][$Name] = $Value }
function Remove-ItemProperty { param($Path, $Name, $ErrorAction) $R[(K $Path)].Remove($Name) }
function Remove-Item { param($Path, [switch]$Recurse, [switch]$Force) @($R.Keys) | Where-Object { $_.StartsWith((K $Path)) } | ForEach-Object { $R.Remove($_) } }
$cmd = 'HKCU:\Software\Classes\nxm\shell\open\command'
function Now { $v = (Get-ItemProperty $cmd).'(default)'; if ($v) { "NOW $v" } else { 'NOW nothing' } }
"""
        ours = r'"C:\Program Files\Ally Companion\AllyCompanion.exe" nxm --show "%1"'
        other = r"""New-Item 'HKCU:\Software\Classes\nxm' | Out-Null; New-Item $cmd | Out-Null; Set-ItemProperty $cmd '(Default)' '"C:\Vortex.exe" "%1"'
"""
        on = capabilities._nxm_registry_script(unregister=False, command=ours) + "Now\n"
        off = capabilities._nxm_registry_script(unregister=True) + "Now\n"
        ours_now, vortex_now = f"NOW {ours}", r'NOW "C:\Vortex.exe" "%1"'
        for label, script, expected in (
            ("nothing before", on + on + off, [ours_now, ours_now, "NOW nothing"]),
            ("another app before", other + on + on + off, [ours_now, ours_now, vortex_now]),
            ("another app took over", on + other + off, [ours_now, vortex_now]),
        ):
            with self.subTest(label):
                res = LocalWindowsTransport().run_powershell(pretend + script, timeout=30)
                self.assertTrue(res.ok, res.stderr)
                self.assertEqual([ln for ln in res.stdout.splitlines() if ln.startswith("NOW")], expected, res.stdout)


if __name__ == "__main__":
    unittest.main()
