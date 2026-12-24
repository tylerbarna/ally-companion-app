"""Going back to an earlier version from the page: the list, the choice, and the handheld."""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from threading import Thread
from typing import Any
from unittest import mock

from ally_companion import __version__, updates
from ally_companion.web import server
from ally_companion.web.server import create_server


class GoBackPageTests(unittest.TestCase):
    def start(self, *, demo: bool) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"ALLY_COMPANION_CONFIG_DIR": str(Path(tmp.name) / "settings")})
        env.start()
        self.addCleanup(env.stop)
        self.server, self.state = create_server(port=0, demo=demo)
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.state.cleanup)
        self.addCleanup(self.state.lock_manager.release)  # an update keeps it until the program ends
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def ask(self, path: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.state.port}{path}", data=json.dumps(body).encode(),
            headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def job(self, out: dict[str, Any]) -> Any:
        end = time.monotonic() + 20
        while True:
            job = self.state.job_manager.get(out["job"]["job_id"])
            assert job is not None
            if job.status not in ("queued", "running"):
                return job
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)

    def test_the_list_and_the_choice(self) -> None:
        self.start(demo=False)
        found = [{"version": "1.1.4", "date": "2026-12-23", "news": "- x", "size": 5}]
        with mock.patch.object(updates, "earlier_versions", return_value=found):
            code, out = self.ask("/api/updates/earlier", {})
        self.assertEqual((code, out["versions"], out["version"], out["oldest"]), (200, found, __version__, "1.1.4"))
        with mock.patch.object(updates, "earlier_versions", side_effect=updates.UpdateError("GitHub is away.")):
            code, out = self.ask("/api/updates/earlier", {})
        self.assertEqual((code, out["error"]), (400, "GitHub is away."))

    def test_going_back_takes_the_chosen_version_and_an_update_never_does(self) -> None:
        self.start(demo=False)
        closed: list[int] = []
        self.state.quit_app = lambda: closed.append(1)
        for path, called, other in (("go-back", "prepare_earlier", "prepare"), ("install", "prepare", "prepare_earlier")):
            with (
                self.subTest(path=path),
                mock.patch.object(updates, called, side_effect=updates.UpdateError("Not that one.")) as right,
                mock.patch.object(updates, other) as wrong,
                mock.patch.object(server, "start_helper") as begun,
            ):
                job = self.job(self.ask(f"/api/updates/{path}", {"version": "1.1.4"})[1])
                self.assertEqual((job.status, job.error), ("failed", "Not that one."))
                self.assertIn("1.1.4", [*right.call_args.args, *right.call_args.kwargs.values()])
                wrong.assert_not_called()
                begun.assert_not_called()
        with (
            mock.patch.object(updates, "prepare_earlier", return_value={"version": "1.1.4", "work_dir": "x"}),
            mock.patch.object(server, "start_helper") as begun,
            mock.patch.object(server.threading, "Timer"),
        ):
            job = self.job(self.ask("/api/updates/go-back", {"version": "1.1.4"})[1])
        self.assertEqual((job.status, job.result["version"], begun.call_args.args[1]), ("completed", "1.1.4", "1.1.4"))
        self.assertTrue(self.state.closing_for_update)

    def test_the_handheld_gets_an_older_app_only_after_a_yes(self) -> None:
        self.start(demo=False)
        for body, older in (({}, False), ({"allow_older": False}, False), ({"allow_older": "true"}, False), ({"allow_older": True}, True)):
            with mock.patch.object(server, "deploy_local_app_to_handheld", return_value={"ok": True}) as put:
                self.ask("/api/setup/deploy-handheld-app", body)
            self.assertIs(put.call_args.kwargs["allow_older"], older)

    def test_preview_mode_installs_nothing(self) -> None:
        self.start(demo=True)
        with (
            mock.patch.object(updates, "earlier_versions") as asked,
            mock.patch.object(updates, "prepare_earlier") as fetched,
            mock.patch.object(server.time, "sleep"),
        ):
            _, out = self.ask("/api/updates/earlier", {})
            self.assertTrue(out["versions"])
            self.assertNotIn(__version__, [v["version"] for v in out["versions"]])
            self.assertTrue(self.job(self.ask("/api/updates/go-back", {"version": out["versions"][0]["version"]})[1]).result["preview"])
        asked.assert_not_called()
        fetched.assert_not_called()


if __name__ == "__main__":
    unittest.main()
