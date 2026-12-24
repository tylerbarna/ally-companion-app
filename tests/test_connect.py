"""Connecting without typing: the handheld's side, its helper with an administrator's rights, and the search."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from ally_companion import connect, pairing_wizard
from ally_companion.pairing_wizard import (
    PendingPinPairing,
    compute_pair_code,
    compute_pair_commitment,
)
from ally_companion.safety import SafetyViolationError
from ally_companion.web import server as web_server
from ally_companion.web.server import create_server

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGFsbHktY29tcGFuaW9uLXRlc3Qta2V5LW5vdC1yZWFsISE= test"
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIGFsbHktY29tcGFuaW9uLXRlc3QtaG9zdC1ub3QtcmVhbCE= host"


def free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as sock:
        return int(sock.getsockname()[1])


def given_to(command: str) -> dict[str, str]:
    """Read what the approved command passes to the script."""
    text = base64.b64decode(command).decode("utf-16-le")
    pairs = re.findall(r"-(\w+) \(\[Text\.Encoding\]::UTF8\.GetString\(\[Convert\]::FromBase64String\('([^']*)'\)\)\)", text)
    return {name: base64.b64decode(value).decode("utf-8") for name, value in pairs}


class StandInHelper:
    """Does what Connect-This-Handheld.ps1 does, without a window and without changing anything."""

    def __init__(self, result: str = "done", first: str = "open", choose: bool = True, pause: float = 0.3) -> None:
        self.result, self.first, self.choose, self.pause = result, first, choose, pause
        self.codes: list[str] = []
        self.keys: list[str] = []
        self.answers: list[bool] = []
        self.given: dict[str, str] = {}
        self.ended = threading.Event()
        self.finish = threading.Event()

    def launch(self, command: str):
        self.given = given_to(command)
        threading.Thread(target=self._run, daemon=True).start()
        return lambda: not self.ended.is_set()

    def _run(self) -> None:
        me = {"token": self.given["Token"], "state": self.first, "id": "", "nonce": "", "error": "" if self.first == "open" else "No."}
        commitment, choose_at = "", 0.0
        with socket.create_connection(("127.0.0.1", int(self.given["Port"]))) as line, line.makefile("rwb") as both:
            while True:
                both.write(json.dumps(me).encode() + b"\n")
                both.flush()
                raw = both.readline()
                if not raw:
                    break
                ask = json.loads(raw)
                if ask["want"] == "close" and me["state"] != "applying":
                    break
                if me["state"] == "applying" and self.finish.is_set():
                    me["state"] = "done"
                if ask["want"] == "start" and ask["id"] != me["id"]:
                    commitment = ask["commitment"]
                    me.update(id=ask["id"], state="started", nonce=secrets.token_hex(32), error="")
                elif ask["want"] == "reveal" and me["state"] == "started":
                    fields = (ask["public_key"], ask["allowed_subnet"], ask["include_tailscale"], bytes.fromhex(ask["client_nonce"]))
                    if compute_pair_commitment(*fields) != commitment:
                        me.update(state="denied", error="Something changed on the way.")
                    else:
                        self.codes.append(compute_pair_code(bytes.fromhex(self.given["CertSha"]), *fields, bytes.fromhex(me["nonce"])))
                        self.keys.append(ask["public_key"])
                        me["state"] = "choosing"
                        choose_at = time.monotonic() + self.pause
                elif ask["want"] == "cancel" and me["state"] == "choosing":
                    me.update(state="denied", error="It was cancelled on the computer.")
                elif me["state"] == "choosing" and self.choose and time.monotonic() > choose_at:
                    me.update(state=self.result, error="" if self.result in ("done", "applying") else "It was refused.")
                time.sleep(0.02)
        self.ended.set()


class WithKey(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        patcher = mock.patch.object(
            pairing_wizard, "ensure_companion_ssh_key",
            lambda **_kw: {"public_key": KEY, "key_path": str(self.tmp / "key"), "fingerprint": "SHA256:x"},
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.port = free_port()

    def handheld(self, launch, **more) -> connect.HandheldSide:
        more.setdefault("networks", lambda: [{"index": 7, "name": "Home", "public": False}])
        side = connect.HandheldSide(port=self.port, bind_host="127.0.0.1", launch=launch, host_key=lambda: HOST_KEY, **more)
        self.addCleanup(side.stop)
        side.start([])
        return side

    def until(self, side: connect.HandheldSide, *stages: str, seconds: float = 20) -> dict:
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            now = side.status()
            if now["stage"] in stages:
                return now
            time.sleep(0.05)
        self.fail(f"waited for {stages}, it is {side.status()}")

    def computer(self) -> PendingPinPairing:
        return PendingPinPairing(handheld_host="127.0.0.1", pin="", pair_port=self.port, needs_pin=False)


class TheHandheldsSide(WithKey):
    def test_both_show_the_same_code_and_the_computer_gets_what_it_needs(self) -> None:
        helper = StandInHelper()
        side = self.handheld(helper.launch)
        self.until(side, "waiting")
        pending = self.computer()
        self.assertEqual(helper.codes, [pending.code])
        self.assertEqual(helper.keys, [KEY])
        done = pending.wait(10)
        self.assertEqual((done["status"], done["ssh_host_key"], done["ssh_port"]), ("done", HOST_KEY, 22))
        self.assertTrue(done["ssh_user"] and done["hostname"])
        self.until(side, "connected")
        self.assertTrue(helper.ended.wait(10), "the helper has to end, or its firewall rule stays")

    def test_the_port_is_closed_until_the_helper_has_opened_the_firewall(self) -> None:
        side = self.handheld(lambda _command: lambda: True)  # Windows still asks
        time.sleep(0.4)
        self.assertEqual(connect._who_answers(["127.0.0.1"], self.port), [])
        self.assertIn(side.status()["stage"], ("permission", "opening"))

    def test_a_network_that_stays_public_is_said(self) -> None:
        side = self.handheld(StandInHelper().launch, networks=lambda: [{"index": 7, "name": "Work", "public": True}])
        self.until(side, "waiting")
        end = time.monotonic() + 5
        while not side.status()["problem"] and time.monotonic() < end:
            time.sleep(0.05)
        self.assertIn("still treats this network as public", side.status()["problem"])

    def test_no_from_windows_is_said_plainly(self) -> None:
        def refuse(_command: str):
            raise SafetyViolationError(connect.NO_PERMISSION)

        now = self.until(self.handheld(refuse), "stopped")
        self.assertIn("nothing was changed", now["problem"])

    def test_a_helper_that_ends_at_once_does_not_leave_the_page_waiting(self) -> None:
        now = self.until(self.handheld(lambda _command: lambda: False), "stopped", seconds=8)
        self.assertTrue(now["problem"])

    def test_a_problem_of_the_helper_is_shown(self) -> None:
        now = self.until(self.handheld(StandInHelper(first="failed").launch), "stopped")
        self.assertEqual(now["problem"], "No.")

    def test_refused_on_the_handheld_and_then_tried_again(self) -> None:
        helper = StandInHelper(result="denied")
        side = self.handheld(helper.launch)
        self.until(side, "waiting")
        with self.assertRaisesRegex(SafetyViolationError, "refused"):
            self.computer().wait(10)
        self.assertEqual(side.status()["stage"], "waiting")
        self.assertIn("refused", side.status()["problem"])
        helper.result = "done"
        self.assertEqual(self.computer().wait(10)["status"], "done")
        self.assertEqual(len(set(helper.codes)), 2)

    def test_only_one_computer_at_a_time(self) -> None:
        side = self.handheld(StandInHelper(choose=False).launch)
        self.until(side, "waiting")
        first = self.computer()
        with self.assertRaisesRegex(SafetyViolationError, "Another computer"):
            self.computer()
        self.assertEqual(first.poll()["status"], "awaiting_confirmation")
        first.cancel()
        self.until(side, "waiting")
        self.assertIn("cancelled", side.status()["problem"])

    def test_a_new_code_at_any_time_and_the_old_one_is_worthless(self) -> None:
        helper = StandInHelper(choose=False)
        side = self.handheld(helper.launch)
        self.until(side, "waiting")
        first = self.computer()
        self.until(side, "choose")
        first.cancel()
        second = self.computer()  # at once, without waiting for the first window to close
        self.assertNotEqual(first.code, second.code)
        self.assertEqual(helper.codes, [first.code, second.code])
        with self.assertRaises(SafetyViolationError):
            first.poll()
        helper.choose = True
        self.assertEqual(second.wait(20)["status"], "done")

    def test_a_key_that_was_swapped_on_the_way_is_not_accepted(self) -> None:
        helper = StandInHelper()
        self.until(self.handheld(helper.launch), "waiting")
        real_post = PendingPinPairing._post

        def swap(pending, path, payload):
            if path == "/pair/reveal":
                payload = {**payload, "public_key": KEY.replace("test", "other")}
            return real_post(pending, path, payload)

        with mock.patch.object(PendingPinPairing, "_post", swap), self.assertRaisesRegex(SafetyViolationError, "changed on the way"):
            self.computer()
        self.assertEqual(helper.keys, [])

    def test_another_program_cannot_speak_for_the_helper(self) -> None:
        commands: list[str] = []
        side = self.handheld(lambda command: commands.append(command) or (lambda: True))
        end = time.monotonic() + 5
        while not commands and time.monotonic() < end:
            time.sleep(0.02)
        with socket.create_connection(("127.0.0.1", int(given_to(commands[0])["Port"]))) as line:
            line.sendall(b'{"token": "0", "state": "open"}\n')
            line.settimeout(5)
            self.assertEqual(line.recv(100), b"")
        self.assertEqual(side.status()["stage"], "opening")

    def test_a_setup_that_has_begun_is_finished_even_after_stop(self) -> None:
        helper = StandInHelper(result="applying")
        side = self.handheld(helper.launch)
        self.until(side, "waiting")
        pending = self.computer()
        self.until(side, "setting_up")
        side.stop()
        time.sleep(1)
        self.assertEqual(pending.poll()["status"], "applying")
        helper.finish.set()
        self.assertEqual(pending.wait(20)["status"], "done")

    def test_a_new_one_waits_until_the_last_one_is_gone(self) -> None:
        helper = StandInHelper()
        side = self.handheld(helper.launch)
        self.until(side, "waiting")
        side.make_room()
        self.assertTrue(helper.ended.is_set())
        self.assertEqual(connect._who_answers(["127.0.0.1"], self.port), [])
        self.until(self.handheld(StandInHelper().launch), "waiting")

    def test_no_second_question_while_windows_is_still_asking(self) -> None:
        answer = threading.Event()
        self.addCleanup(answer.set)
        side = self.handheld(lambda _command: answer.wait(20) and (lambda: False))
        self.until(side, "permission")
        with self.assertRaisesRegex(SafetyViolationError, "Answer that question first"):
            side.make_room(0.3)

    def test_stop_ends_everything(self) -> None:
        helper = StandInHelper()
        side = self.handheld(helper.launch)
        self.until(side, "waiting")
        side.stop()
        self.assertTrue(helper.ended.wait(5))
        self.until(side, "stopped")
        end = time.monotonic() + 5
        while connect._who_answers(["127.0.0.1"], self.port) and time.monotonic() < end:
            time.sleep(0.1)
        self.assertEqual(connect._who_answers(["127.0.0.1"], self.port), [])


class ThePageOnTheComputer(WithKey):
    def ask(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.state.port}{path}", data=json.dumps(body).encode(),
            headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read())

    def test_a_person_who_walks_back_slowly_is_still_connected(self) -> None:
        env = mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(self.tmp / "settings")})
        env.start()
        self.addCleanup(env.stop)
        server, self.state = create_server(port=0, demo=False)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        for undo in (self.state.cleanup, self.state.lock_manager.release, server.server_close, server.shutdown):
            self.addCleanup(undo)
        side = self.handheld(StandInHelper().launch)
        self.until(side, "waiting")
        begun = self.ask("/api/setup/pin-pair", {"host": "127.0.0.1", "pair_port": self.port})
        self.assertFalse(begun["needs_pin"])
        mine = {"pairing_id": begun["pairing_id"]}
        end = time.monotonic() + 20
        while (now := self.ask("/api/setup/pin-pair/status", mine))["status"] != "done" and time.monotonic() < end:
            time.sleep(0.1)
        self.assertEqual((now["status"], now["confirmed"]), ("done", False))
        while connect._who_answers(["127.0.0.1"], self.port) and time.monotonic() < end:
            time.sleep(0.1)  # the handheld is finished and does not answer any more
        got: list[dict] = []
        with mock.patch.object(web_server, "finish_pin_pairing", lambda _cfg, _pending, said: got.append(said) or {"ok": True}):
            self.assertEqual(self.ask("/api/setup/pin-pair/confirm", mine)["status"], "paired")
        self.assertEqual(got[0]["ssh_host_key"], HOST_KEY)


class TheSearch(WithKey):
    def test_finds_a_waiting_handheld_by_name(self) -> None:
        self.until(self.handheld(StandInHelper().launch), "waiting")
        finder = connect.Finder(self.port, lambda: ["127.0.0.1"])
        end = time.monotonic() + 10
        while not (found := finder.look()["found"]) and time.monotonic() < end:
            time.sleep(0.1)
        self.assertEqual([(one["address"], one["needs_pin"]) for one in found], [("127.0.0.1", False)])
        self.assertTrue(found[0]["name"])

    def test_finds_an_older_window_with_a_pin(self) -> None:
        server = pairing_wizard.TemporaryPinPairingServer(bind_host="127.0.0.1", port=0, pin="123456")
        server.start_background()
        self.addCleanup(server.stop)
        one = connect.ask_who("127.0.0.1", server.port)
        self.assertTrue(one and one["needs_pin"])

    def test_other_programs_on_that_port_are_not_handhelds(self) -> None:
        with socket.create_server(("127.0.0.1", self.port)):
            self.assertEqual(connect._who_answers(["127.0.0.1"], self.port), ["127.0.0.1"])
            self.assertIsNone(connect.ask_who("127.0.0.1", self.port, timeout=0.5))

    def test_looks_only_next_to_its_own_addresses(self) -> None:
        near = connect.nearby_addresses(["192.168.1.20", "192.168.1.21", "192.0.2.5", "198.51.100.2", "203.0.113.2"])
        self.assertEqual(len(near), 3 * 254)
        self.assertEqual({a.rpartition(".")[0] for a in near}, {"192.168.1", "192.0.2", "198.51.100"})

    def test_stops_looking_when_nobody_asks_any_more(self) -> None:
        finder = connect.Finder(self.port, list)
        finder.look()
        finder._asked = time.monotonic() - 100
        end = time.monotonic() + 8
        while finder._running and time.monotonic() < end:
            time.sleep(0.1)
        self.assertFalse(finder._running)


# In the real script only these change: what touches Windows does nothing, and the window is made but not shown. A small
# clock presses the button that the test names in a file.
_NO_CHANGES = r"""
function Get-NetFirewallRule { }
function Remove-NetFirewallRule { }
function New-NetFirewallRule { Add-Content -LiteralPath $env:ALLY_TEST_LOG -Value "rule $args" }
function Get-NetConnectionProfile { param($InterfaceIndex, $ErrorAction) @{ Name = 'Home'; InterfaceIndex = $InterfaceIndex } }
function Set-NetConnectionProfile { Add-Content -LiteralPath $env:ALLY_TEST_LOG -Value "network $args" }
"""
_UNSEEN = r"""    [System.Windows.Forms.Control].GetMethod('CreateControl', [Reflection.BindingFlags]'NonPublic,Instance', $null, [Type[]]@([bool]), $null).Invoke($Form, @($true)) | Out-Null
    Set-Content -LiteralPath $env:ALLY_TEST_WINDOW -Value (@($Form.Controls | ForEach-Object { $_.Text -replace "`n", ' ' }) -join "`n") -Encoding UTF8
    $clock = New-Object System.Windows.Forms.Timer
    $clock.Interval = 100
    $clock.Tag = $Form
    $clock.Add_Tick({
        if (-not (Test-Path -LiteralPath $env:ALLY_TEST_PRESS)) { return }
        $this.Stop()
        $name = [IO.File]::ReadAllText($env:ALLY_TEST_PRESS).Trim()
        Remove-Item -LiteralPath $env:ALLY_TEST_PRESS
        $button = @($this.Tag.Controls | Where-Object { $_.Text -eq $name })[0]
        [System.Windows.Forms.Button].GetMethod('OnClick', [Reflection.BindingFlags]'NonPublic,Instance').Invoke($button, @([EventArgs]::Empty))
    })
    $clock.Start()
"""
_STAND_IN_SETUP = r"""param([string]$AuthorizedPublicKey, [string]$AllowedSubnet = '', [switch]$IncludeTailscaleSubnet, [switch]$ReplaceExistingConfig)
$ErrorActionPreference = 'Stop'
if ($env:ALLY_TEST_CUSTOM -and -not $ReplaceExistingConfig) { throw "It has custom settings. To continue, re-run with -ReplaceExistingConfig; it is backed up." }
if ($env:ALLY_TEST_BROKEN) { throw 'Windows could not download OpenSSH Server.' }
Start-Sleep -Milliseconds 700
Add-Content -LiteralPath $env:ALLY_TEST_LOG -Value "setup $AuthorizedPublicKey $IncludeTailscaleSubnet"
"""


@unittest.skipUnless(os.name == "nt", "The script needs Windows' own PowerShell.")
class TheRealScript(WithKey):
    def setUp(self) -> None:
        super().setUp()
        self.log, self.window, self.press_file = (self.tmp / n for n in ("log.txt", "window.txt", "press.txt"))
        self.env = {
            **{k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"},
            "ALLY_TEST_LOG": str(self.log), "ALLY_TEST_WINDOW": str(self.window), "ALLY_TEST_PRESS": str(self.press_file),
        }
        source = connect._helper_source()
        shown = "    $Form.Show()\n    $Form.Hide()\n    $Form.Show()\n    $Form.Activate()\n"
        self.assertIn(shown, source)
        self.assertNotIn(".Show()", source.replace(shown, ""))  # no window may appear on the screen of whoever runs this
        for target, name, value in (
            (connect, "_helper_source", lambda: source.replace(shown, _UNSEEN)),
            (connect, "_load_setup_handheld_ps1_source", lambda: _STAND_IN_SETUP),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def launch(self, command: str):
        text = _NO_CHANGES + base64.b64decode(command).decode("utf-16-le")
        program = subprocess.Popen(
            ["powershell.exe", "-NoProfile", "-Sta", "-ExecutionPolicy", "Bypass", "-EncodedCommand", base64.b64encode(text.encode("utf-16-le")).decode()],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.program = program
        self.addCleanup(lambda: program.poll() is not None or program.kill())
        return lambda: program.poll() is None

    def shown(self) -> list[str]:
        end = time.monotonic() + 15
        while time.monotonic() < end:
            with contextlib.suppress(PermissionError):  # the script is still writing it
                if self.window.is_file() and (text := self.window.read_text(encoding="utf-8-sig").strip()):
                    self.window.unlink()
                    return text.splitlines()
            time.sleep(0.05)
        self.fail("no window came")

    def press(self, name: str) -> None:
        fresh = self.tmp / "press.new"
        fresh.write_text(name, encoding="utf-8")
        os.replace(fresh, self.press_file)

    def test_from_the_first_word_to_connected(self) -> None:
        side = connect.HandheldSide(port=self.port, bind_host="127.0.0.1", launch=self.launch, host_key=lambda: HOST_KEY)
        self.addCleanup(side.stop)
        side.start([{"index": 7, "name": "Home"}])
        self.until(side, "waiting", seconds=40)
        pending = self.computer()
        codes = [line for line in self.shown() if re.fullmatch(r"[A-Z2-9]{4}-[A-Z2-9]{4}", line)]
        self.assertEqual(len(set(codes)), 3)
        self.assertIn(pending.code, codes)
        self.assertEqual(side.status()["stage"], "choose")
        self.press(pending.code)
        self.assertEqual(pending.wait(30)["status"], "done")
        self.assertEqual(self.program.wait(20), 0, self.program.stderr and self.program.stderr.read()[-800:])
        log = self.log.read_text(encoding="utf-8-sig")
        self.assertIn(f"setup {KEY} True", log)
        self.assertIn("network -InterfaceIndex 7 -NetworkCategory Private", log)
        self.assertRegex(log, r"rule .*-LocalPort \d+ -Profile Private -RemoteAddress LocalSubnet -Program .+\.exe")

    def test_a_wrong_code_lets_nobody_in_and_three_end_it(self) -> None:
        side = self.handheld(self.launch)
        self.until(side, "waiting", seconds=40)
        for turn in range(3):
            pending = self.computer()
            wrong = next(line for line in self.shown() if "-" in line and len(line) == 9 and line != pending.code)
            self.press(wrong)
            with self.assertRaises(SafetyViolationError):
                pending.wait(15)
            self.assertEqual(self.until(side, "stopped" if turn == 2 else "waiting")["stage"], "stopped" if turn == 2 else "waiting")
        self.assertNotIn("setup", self.log.read_text(encoding="utf-8-sig"))

    def test_none_of_these_and_cancelled_on_the_computer(self) -> None:
        side = self.handheld(self.launch)
        self.until(side, "waiting", seconds=40)
        pending = self.computer()
        self.shown()
        self.press("None of these")
        with self.assertRaisesRegex(SafetyViolationError, "refused"):
            pending.wait(15)
        pending = self.computer()
        self.shown()
        pending.cancel()
        self.assertIn("cancelled", self.until(side, "waiting")["problem"])
        self.assertNotIn("setup", self.log.read_text(encoding="utf-8-sig"))

    def test_own_settings_for_remote_access_are_only_replaced_after_a_yes(self) -> None:
        self.env["ALLY_TEST_CUSTOM"] = "1"
        side = self.handheld(self.launch)
        self.until(side, "waiting", seconds=40)
        for answer, ends in (("Stop", "denied"), ("Replace them", "done")):
            pending = self.computer()
            self.shown()
            self.press(pending.code)
            self.assertIn("Replace them", self.shown())
            self.assertEqual(side.status()["stage"], "replace")
            self.press(answer)
            if ends == "denied":
                with self.assertRaisesRegex(SafetyViolationError, "keeps its own settings"):
                    pending.wait(15)
                self.assertNotIn("setup", self.log.read_text(encoding="utf-8-sig"))
            else:
                self.assertEqual(pending.wait(30)["status"], "done")

    def test_a_setup_that_fails_says_why(self) -> None:
        self.env["ALLY_TEST_BROKEN"] = "1"
        self.until(self.handheld(self.launch), "waiting", seconds=40)
        pending = self.computer()
        self.shown()
        self.press(pending.code)
        with self.assertRaisesRegex(SafetyViolationError, "could not download OpenSSH"):
            pending.wait(30)

    def test_it_ends_when_the_app_is_gone(self) -> None:
        side = self.handheld(self.launch)
        self.until(side, "waiting", seconds=40)
        side.stop()
        self.assertEqual(self.program.wait(15), 0)


if __name__ == "__main__":
    unittest.main()
