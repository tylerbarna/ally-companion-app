"""A connection that is cut never leaves half a backup, a raw command line or a guess about what happened."""

from __future__ import annotations

import contextlib
import http.client
import json
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

from ally_companion.discovery.paths import DiscoveredEnvironment
from ally_companion.features import (
    cleaner,
    controller,
    emudeck,
    presets,
    rescue,
    saves,
    startup,
    storage,
)
from ally_companion.features.mods import sources
from ally_companion.safety import (
    SafetyViolationError,
    assert_remote_answer,
    lost_connection,
    parse_remote_json_result,
    plain_error,
)
from ally_companion.transport import ssh
from ally_companion.transport.base import CommandResult
from tests.test_wave3_mods_ecosystem import _TempHandheldTransport

NEVER_THERE = CommandResult(255, "", "ssh: connect to host 192.168.1.45 port 22: Operation timed out")
CUT_OFF = (
    CommandResult(255, "", "client_loop: send disconnect: Broken pipe"),
    CommandResult(255, "", "Connection to 192.168.1.45 closed by remote host."),
    CommandResult(255, "", "There was no answer within 60 seconds."),
    CommandResult(255, '{"ok": tr', ""),
    CommandResult(255, "", ""),
)


def _environment(root: Path) -> DiscoveredEnvironment:
    return DiscoveredEnvironment(
        username="Player", steam_path=str(root / "Steam"), steam_libraries=[str(root / "Steam")], xbox_roots=[], emulation_roots=[],
        volumes=[], backup_root=str(root / "AllyCompanion"), user_profile=str(root / "User"),
    )


class WhatThePersonReadsTests(unittest.TestCase):
    def _said(self, run: Callable[[Any], Any], answer: CommandResult) -> str:
        handheld = mock.Mock()
        handheld.run_python.return_value = handheld.run_powershell.return_value = answer
        try:
            out = run(handheld)
        except SafetyViolationError as exc:
            return str(exc)
        self.assertFalse(out["ok"], out)
        return str(out.get("error") or out.get("output"))

    def test_every_action_says_what_may_have_happened(self) -> None:
        env = _environment(Path(tempfile.gettempdir()).resolve())
        listing = {"ok": True, "backup_dir": "D:\\AllyCompanion\\Saves", "snapshots": [{"snapshot_id": "a", "kind": "x"}, {"snapshot_id": "b"}]}
        actions: dict[str, tuple[Callable[[Any], Any], str]] = {
            "startup entry": (lambda t: startup.set_user_startup_app_enabled(t, name="Discord", enabled=False), "Refresh the list"),
            "startup restore": (lambda t: startup.restore_user_startup_defaults(t), "Refresh the list"),
            "close a program": (lambda t: rescue.close_hung_application(t, pid=4321, process_name="Game"), "Refresh the list"),
            "power preset": (lambda t: presets.apply_preset(t, "restore_windows_defaults", dry_run=False), "Choose the same preset again"),
            "controller backup": (lambda t: controller.backup_controller_profiles(t, dry_run=False), "Look in the list"),
            "cleaning up": (lambda t: cleaner.preview_or_clean_orphaned_caches(t, dry_run=False), "Scan again"),
            "emulator saves": (lambda t: emudeck.backup_emudeck_saves(t, dry_run=False), "Look in the list"),
            "delete a backup": (lambda t: saves.delete_save_snapshot(t, snapshot_id="b", dry_run=False), "Choose Refresh"),
            "move a game": (lambda t: storage._parse_move_command_result(t.run_python("", 1)), "the original stays"),
        }
        with (
            mock.patch.object(controller, "discover_environment", return_value=env),
            mock.patch.object(cleaner, "discover_environment", return_value=env),
            mock.patch.object(emudeck, "discover_environment", return_value=env),
            mock.patch.object(saves, "list_save_snapshots", return_value=listing),
            mock.patch.object(saves, "only_backup_of", return_value=[]),
            mock.patch.object(saves, "device_operation"),
        ):
            for name, (run, where_to_look) in actions.items():
                for answer in CUT_OFF:
                    with self.subTest(action=name, answer=answer):
                        said = self._said(run, answer)
                        self.assertTrue(said.startswith("The handheld stopped answering before it was done. "), said)
                        self.assertIn(where_to_look, said)
                with self.subTest(action=name, answer="never there"):
                    said = self._said(run, NEVER_THERE)
                    self.assertIn("could not be reached, so nothing was changed", said)
                    self.assertNotIn("192.168", said)

    def test_an_answer_of_the_handheld_is_kept(self) -> None:
        for answer in (
            CommandResult(0, '{"ok": true}', ""),
            CommandResult(1, "", "Access is denied"),
            CommandResult(255, '{"ok": false, "error": "The drive is full"}', ""),
            CommandResult(255, "", "player@192.168.1.45: Permission denied (publickey)."),
            CommandResult(255, "", "Host key verification failed."),
        ):
            self.assertEqual(lost_connection(answer), "", answer)
        with self.assertRaisesRegex(SafetyViolationError, "drive is full"):
            parse_remote_json_result(CommandResult(255, '{"ok": false, "error": "The drive is full"}', ""), "x")
        with self.assertRaisesRegex(SafetyViolationError, "nothing was changed"):
            assert_remote_answer(NEVER_THERE, "mod change", "Look at the mods.")
        with self.assertRaisesRegex(SafetyViolationError, "did not confirm the mod change.*Look at the mods"):
            assert_remote_answer(CUT_OFF[0], "mod change", "Look at the mods.")

    def test_a_time_limit_never_shows_the_command(self) -> None:
        transport = ssh.SshTransport(host="192.168.1.45", ssh_user="player")
        slow = subprocess.TimeoutExpired(["ssh", "player@192.168.1.45", "secret script"], 7)
        with mock.patch.object(ssh, "_run_ssh_text", side_effect=slow):
            for run in (transport.run_python, transport.run_powershell):
                answer = run("print(1)", timeout=7)
                self.assertEqual((answer.returncode, answer.stdout), (255, ""))
                self.assertEqual(answer.stderr, "There was no answer within 7 seconds.")


class CrashTests(unittest.TestCase):
    """A script that fails on the handheld is told in one sentence, never as a list of code lines."""

    def _answer(self, script: str) -> CommandResult:
        """Run a real script and pass on what it printed, as SSH does."""

        def run(_cmd: list[str], *, input_text: str, timeout: int, ssh_key: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run([sys.executable, "-"], input=input_text, capture_output=True, text=True, timeout=timeout, check=False)

        with mock.patch.object(ssh, "_run_ssh_text", run):
            return ssh.SshTransport(host="192.168.1.45", ssh_user="player").run_python(script)

    def test_a_crash_is_one_sentence(self) -> None:
        for script, expected in (
            ("raise PermissionError(13, 'Access is denied')", "The handheld reported a problem: [Errno 13] Access is denied"),
            ("raise RuntimeError('The card is locked')", "The handheld reported a problem: The card is locked"),
            ("{}['games']", "The handheld reported a problem: KeyError: 'games'"),
            ("raise OSError(28, 'No space left on device')", "The drive is full. Free up some space, then try again. (The handheld reported a problem: "),
        ):
            answer = self._answer(script)
            self.assertEqual(answer.returncode, 1)
            self.assertTrue(answer.stderr.startswith(expected), answer.stderr)
            self.assertNotIn("Traceback", answer.stderr)
            self.assertNotIn("line 1", answer.stderr)
            assert_remote_answer(answer, "mod change", "Look at the mods.")  # it did answer, so this must not say otherwise
        for full in ("[Errno 28] No space left on device", "[WinError 112] There is not enough space on the disk"):
            with self.assertRaisesRegex(SafetyViolationError, "^The drive is full. Free up some space"):
                parse_remote_json_result(CommandResult(0, json.dumps({"ok": False, "error": full}), ""), "x", require_ok=True)
        self.assertEqual(self._answer("import sys; sys.stderr.write('a plain warning')").stderr, "a plain warning")


class HalfABackupTests(unittest.TestCase):
    def test_a_controller_backup_that_is_cut_off_is_not_listed(self) -> None:
        stop_at_the_end = (
            "import os, zipfile\n_real = zipfile.ZipFile.writestr\n"
            "def _cut(self, name, *a, **k):\n    if name == 'manifest.json': os._exit(255)\n    return _real(self, name, *a, **k)\n"
            "zipfile.ZipFile.writestr = _cut\n"
        )

        class Cut(_TempHandheldTransport):
            def run_python(self, script: str, timeout: int = 30) -> CommandResult:
                return super().run_python(stop_at_the_end + script, timeout)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            profiles = root / "Steam" / "userdata" / "9" / "config" / "controller_configs"
            profiles.mkdir(parents=True)
            (profiles / "game.vdf").write_text("before", encoding="utf-8")
            whole = _TempHandheldTransport(extra_env={"USERPROFILE": str(root / "User")})
            cut = Cut(extra_env={"USERPROFILE": str(root / "User")})
            with mock.patch.object(controller, "discover_environment", return_value=_environment(root)):
                with self.assertRaisesRegex(SafetyViolationError, "stopped answering"):
                    controller.backup_controller_profiles(cut, dry_run=False)
                self.assertEqual(controller.list_controller_profile_backups(whole)["archives"], [])
                name = controller.backup_controller_profiles(whole, dry_run=False)["archive_name"]
                (profiles / "game.vdf").write_text("after", encoding="utf-8")
                with self.assertRaisesRegex(SafetyViolationError, "Restore the same backup again"):
                    controller.restore_controller_profiles(cut, archive_name=name, dry_run=False)
                self.assertEqual((profiles / "game.vdf").read_text(encoding="utf-8"), "after")
                listed = controller.list_controller_profile_backups(whole)["archives"]
                self.assertEqual([b["archive_name"] for b in listed], [name], json.dumps(listed))
                self.assertTrue(controller.restore_controller_profiles(whole, archive_name=name, dry_run=False)["ok"])
                self.assertEqual((profiles / "game.vdf").read_text(encoding="utf-8"), "before")


class CutTransferTests(unittest.TestCase):
    """The SSH program is replaced by one that breaks off at a chosen point."""

    def _transport(self, program: str) -> ssh.SshTransport:
        def start(_cmd: list[str], *, pipe_stdin: bool) -> subprocess.Popen[bytes]:
            return subprocess.Popen(
                [sys.executable, "-c", "import sys, os\nI, O = sys.stdin.buffer, sys.stdout.buffer\n" + program],
                stdin=subprocess.PIPE if pipe_stdin else None, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            )

        patch = mock.patch.object(ssh, "_spawn_ssh_popen", start)
        patch.start()
        self.addCleanup(patch.stop)
        return ssh.SshTransport(host="192.168.1.45", ssh_user="player")

    def test_sending_and_fetching_a_file(self) -> None:
        refused = "sys.stderr.write('ssh: connect to host 192.168.1.45 port 22: Connection refused'); sys.exit(255)"
        gone = "sys.stderr.write('client_loop: send disconnect: Broken pipe'); sys.exit(255)"
        stopped, unreachable = "The handheld stopped answering before it was done", "could not be reached, so nothing was changed"
        with tempfile.TemporaryDirectory() as tmp:
            source, target = Path(tmp) / "a.bin", Path(tmp) / "b.bin"
            source.write_bytes(b"x" * 3_000_000)
            for name, program, expected in (
                ("before it starts", refused, unreachable),
                ("after the first line", "I.readline(); " + gone, stopped),
                ("in the middle", "I.read(1_500_000); " + gone, stopped),
                ("before the answer", "I.read(); " + gone, stopped),
            ):
                with self.subTest(sending=name), self.assertRaises(RuntimeError) as caught:
                    self._transport(program).upload_file(source, r"D:\\Games\\a.bin")
                self.assertIn(expected, str(caught.exception))
            meta = "I.readline(); O.write(b'META {\"size\": 6}\\n'); "
            for name, program, expected in (
                ("before it starts", refused, unreachable),
                ("before the first line", "I.readline(); " + gone, stopped),
                ("in the middle", meta + "O.write(b'D eHh4\\n'); O.flush(); " + gone, stopped),
                ("before the last line", meta + "O.write(b'D eHh4eHh4\\n'); O.flush(); " + gone, stopped),
            ):
                with self.subTest(fetching=name), self.assertRaises(RuntimeError) as caught:
                    self._transport(program).download_file(r"D:\\Games\\a.bin", target)
                self.assertIn(expected, str(caught.exception))
                self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["a.bin"])


ANSWERS = {
    "no answer": b"",
    "nonsense": b"\x00\x01\r\n\r\n",
    "only the start of the head": b"HTTP/1.1 200 OK\r\nContent-Le",
    "half of the file": b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n" + b"x" * 400,
    "half of a file in pieces": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n64\r\n" + b"x" * 40,
}


class CutDownloadTests(unittest.TestCase):
    """A website on this computer that breaks off at a chosen point."""

    def _address(self, answer: bytes) -> str:
        site = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(site.close)

        def serve() -> None:
            with contextlib.suppress(OSError):
                while True:
                    conn, _ = site.accept()
                    with conn:
                        conn.recv(65536)
                        conn.sendall(answer)
                        conn.shutdown(socket.SHUT_WR)

        threading.Thread(target=serve, daemon=True).start()
        return f"http://127.0.0.1:{site.getsockname()[1]}/mod.zip"

    def test_a_download_that_breaks_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(sources, "_sanitize_https_url", lambda url: url):
            target = Path(tmp) / "mod.zip"
            for name, answer in ANSWERS.items():
                with self.subTest(name), self.assertRaisesRegex(SafetyViolationError, "stopped before it finished"):
                    sources.download_mod_file(self._address(answer), target, max_bytes=10_000)
                self.assertFalse(target.exists())

    def test_other_questions_to_a_website(self) -> None:
        shown = set()
        for answer in ANSWERS.values():
            try:
                sources._http_get_json(self._address(answer), timeout=5)
            except (OSError, http.client.HTTPException) as exc:
                shown.add(plain_error(exc))
            except ValueError:
                continue
        self.assertTrue(shown)
        for said in shown:
            self.assertRegex(said, "^The connection to the website was lost")
        self.assertIn("(503)", plain_error(urllib.error.HTTPError("https://x", 503, "busy", {}, None)))  # type: ignore[arg-type]
        self.assertNotIn("ssh", plain_error(subprocess.TimeoutExpired(["ssh", "player@handheld"], 9)))


if __name__ == "__main__":
    unittest.main()
