"""The Overview is read quickly, and never from settings that changed in the meantime."""

from __future__ import annotations

import os
import socket
import tempfile
import threading
import time
import unittest
from typing import Any
from unittest import mock

from ally_companion.config import CompanionConfig
from ally_companion.web import server


class OverviewTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": folder.name})
        env.start()
        self.addCleanup(env.stop)
        self.read_with: list[str] = []
        self.reading, self.checked = threading.Event(), threading.Event()

    def _overview(self, *, answers: bool = True, new_folder: str = "", failures: int = 0, says_so: bool = False) -> dict[str, Any]:
        cfg = CompanionConfig(mode="remote_ssh", host="192.0.2.7", data_root=r"D:\Old")
        transport = mock.Mock(mode_name="remote_ssh")

        def probe(**_kw: Any) -> dict[str, Any]:
            self.assertTrue(self.reading.wait(10), "the reading did not start before the check was over")
            self.checked.set()
            return {"ok": answers, "message": "", "hostname": "ALLY"}

        def read(_transport: Any, *, config: CompanionConfig, **_kw: Any) -> dict[str, Any]:
            self.read_with.append(config.data_root)
            self.reading.set()
            self.checked.wait(10)
            if len(self.read_with) <= failures:
                if says_so:
                    return {"games": [], "excluded": [], "system": {"raw_error": "gone"}}
                raise OSError("gone")
            return {"games": [], "excluded": [], "system": {}, "read_with": config.data_root}

        transport.probe.side_effect = probe
        httpd, state = server.create_server(port=0, cfg=cfg, transport_override=transport)
        self.addCleanup(httpd.server_close)
        self.addCleanup(state.cleanup)

        def sync(_transport: Any) -> dict[str, Any]:
            if new_folder:
                with state.edit_config() as now:
                    now.data_root = new_folder
            return {"ok": True}

        handler = mock.Mock(state=state)
        handler._public_config.return_value = {}
        handler._offline_overview.side_effect = lambda probe, _mode: {"offline": True, "connection": probe}
        with mock.patch.object(server, "collect_overview_snapshot", read), mock.patch.object(state, "sync_preferences", sync):
            made: dict[str, Any] = httpd.RequestHandlerClass._collect_cached_or_fresh_overview(handler, force=True)  # type: ignore[attr-defined]
        return made

    def test_the_long_question_does_not_wait_for_the_short_ones(self) -> None:
        self.assertEqual(self._overview()["read_with"], r"D:\Old")
        self.assertEqual(self.read_with, [r"D:\Old"])

    def test_it_is_read_again_when_the_sync_brought_other_settings(self) -> None:
        self.assertEqual(self._overview(new_folder=r"D:\New")["read_with"], r"D:\New")
        self.assertEqual(self.read_with, [r"D:\Old", r"D:\New"])

    def test_nothing_is_shown_from_a_handheld_that_does_not_answer(self) -> None:
        self.assertTrue(self._overview(answers=False)["offline"])

    def test_a_handheld_that_wakes_up_during_the_first_question_is_asked_once_more(self) -> None:
        for says_so in (False, True):
            self.read_with.clear()
            self.assertEqual(self._overview(failures=1, says_so=says_so)["read_with"], r"D:\Old")
            self.assertEqual(len(self.read_with), 2)

    def test_a_problem_that_stays_is_not_lost(self) -> None:
        with self.assertRaisesRegex(OSError, "gone"):
            self._overview(failures=9)
        self.read_with.clear()
        self.assertIn("connection dropped", self._overview(failures=9, says_so=True)["connection"]["message"])


class RefusedUploadTests(unittest.TestCase):
    def test_the_reason_arrives_while_the_browser_is_still_sending(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        with mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": folder.name}):
            httpd, state = server.create_server(port=0, cfg=CompanionConfig(), transport_override=mock.Mock())
            self.addCleanup(httpd.server_close)
            self.addCleanup(state.cleanup)
            threading.Thread(target=httpd.serve_forever, daemon=True).start()
            self.addCleanup(httpd.shutdown)
            part = b"x" * 200_000
            head = (f"POST /api/transfer/upload HTTP/1.1\r\nHost: 127.0.0.1:{state.port}\r\nX-Ally-Token: {state.token}\r\n"
                    f"X-File-Name: a.bin\r\nX-Background: 1\r\nContent-Length: {len(part) * 6}\r\n\r\n")
            with state.lock_manager.acquire("saves.backup"), socket.create_connection(("127.0.0.1", state.port), 30) as browser:
                browser.sendall(head.encode())
                for _ in range(6):
                    time.sleep(0.1)
                    browser.sendall(part)
                said = b""
                while more := browser.recv(65536):
                    said += more
        self.assertIn(b" 409 ", said.splitlines()[0])
        self.assertIn(b"Another task is still running", said)


if __name__ == "__main__":
    unittest.main()
