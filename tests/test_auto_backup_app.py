"""Automatic backups in the app: when a run begins, what the page is told, and the question before mods change."""

from __future__ import annotations

import contextlib
import io
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from threading import Thread
from typing import Any
from unittest import mock

from ally_companion import __main__ as cli
from ally_companion.config import CompanionConfig, save_config
from ally_companion.features import auto_copies, auto_runs, save_picker
from ally_companion.safety import SafetyViolationError
from ally_companion.sync import (
    _this_computers_saves,
    copies_on_this_computer,
    removed_automatic_copies,
)
from ally_companion.web import auto_backups, server
from ally_companion.web.server import create_server
from tests.test_auto_copies import _photo
from tests.test_auto_runs import _RunCase


class _AppCase(_RunCase):
    demo = False

    def setUp(self) -> None:
        super().setUp()
        env = mock.patch.dict(os.environ, {
            "ALLY_COMPANION_CONFIG_DIR": str(self.root / "computer"), "ALLY_COMPANION_DEVICE_LOCK_DIR": str(self.root / "lock"),
        })
        env.start()
        self.addCleanup(env.stop)
        self.cfg = CompanionConfig(host="handheld.test", ssh_user="Player")
        save_config(self.cfg)
        self.server, self.state = create_server(port=0, cfg=self.cfg, transport_override=None if self.demo else self.tx, demo=self.demo)
        self.auto = self.state.auto_backups
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(self.state.cleanup)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.mods: Any = [{"name": "Map", "version": "1", "enabled": True}]
        look = mock.patch.object(auto_runs, "list_installed_mods", lambda *_a: {"mods": self.mods})
        look.start()
        self.addCleanup(look.stop)

    def know_the_saves(self) -> None:
        save_picker.store_scan(self.cfg, self.scan(), [])

    def ask(self, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.state.port}{path}", data=None if body is None else json.dumps(body).encode(),
            headers={"X-Ally-Token": self.state.token, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def wait(self, until: Callable[[], bool] | None = None) -> None:
        end = time.monotonic() + 30
        while not (until() if until else not self.auto.running()):
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)

    def finished(self) -> dict[str, Any]:
        self.wait()
        job = self.state.job_manager.get(self.auto.job_id)
        assert job is not None
        self.assertEqual((job.status, job.error), ("completed", None))
        return dict(job.result)


class WhenTests(_AppCase):
    def test_nothing_runs_until_a_game_is_chosen(self) -> None:
        self.know_the_saves()
        self.assertFalse(self.auto.tick())
        code, out = self.ask("/api/saves/auto", {"changes": {"games": ["Oak"]}})
        self.assertEqual((code, out["settings"]["games"]), (200, ["Oak"]))
        self.assertTrue(self.auto.tick())
        self.finished()
        self.assertEqual(self.made(), ["Oak"])
        self.assertFalse(self.auto.tick())  # done for today
        _, status = self.ask("/api/saves/auto")
        self.assertEqual([(q["game"], q["state"]) for q in status["queue"]], [("Oak", "done")])
        self.assertIn("Oak", status["last"])

    def test_a_handheld_that_sleeps_is_asked_again_and_nothing_is_claimed(self) -> None:
        self.set(games=["Oak"])
        self.tx.fail_in = "auto_backup.json"
        self.assertFalse(self.auto.tick())
        _, status = self.ask("/api/saves/auto")
        self.assertEqual((status["known"], status["reachable"], "settings" in status), (False, False, False))
        self.tx.fail_in = ""
        self.assertTrue(self.auto.tick())
        self.finished()

    def test_the_last_known_settings_stay_visible_while_it_sleeps(self) -> None:
        self.set(games=["Oak"])
        self.ask("/api/saves/auto")
        self.tx.fail_in = "auto_backup.json"
        _, status = self.ask("/api/saves/auto?fresh=1")
        self.assertEqual((status["known"], status["reachable"], status["settings"]["games"]), (True, False, ["Oak"]))
        code, out = self.ask("/api/saves/auto", {"changes": {"games": []}})
        self.assertEqual((code, "error" in out), (400, True))
        self.tx.fail_in = ""
        self.assertEqual(auto_runs.read_state(self.tx)["settings"]["games"], ["Oak"])

    def test_the_look_at_the_start_waits_for_the_end_of_a_game(self) -> None:
        self.set(games=["Oak"], every="open")
        auto_runs._note(self.tx, game="Oak", at=1, mark="old", looked=0, asked=["Oak"])  # backed up once before
        self.tx.playing = "game:Hades"
        self.assertTrue(self.auto.tick())
        self.assertTrue(self.finished()["playing"])
        self.assertTrue(self.auto.opened)
        self.tx.playing = "explorer"
        self.auto.not_before = 0.0  # ten minutes later
        self.assertTrue(self.auto.tick())
        self.finished()
        self.assertEqual(self.made(), ["Oak"])
        self.play_on()
        self.assertFalse(self.auto.tick())  # only when the app opens

    def test_never_in_preview_mode_and_never_while_the_app_closes(self) -> None:
        self.set(games=["Oak"])
        self.state.job_manager.closing_message = "The app is closing."
        self.assertFalse(self.auto.tick())
        self.state.job_manager.closing_message = ""
        self.state.demo_mode = True
        self.assertFalse(self.auto.tick())
        self.assertEqual(self.made(), [])

    def test_another_handheld_starts_from_nothing(self) -> None:
        self.set(games=["Oak"])
        self.ask("/api/saves/auto")
        self.assertIsNotNone(self.auto.known)
        self.state.config.host = "second.test"
        with mock.patch.object(auto_runs, "read_state", side_effect=SafetyViolationError("asleep")):
            self.assertFalse(self.auto.status()["known"])

    def test_both_locks_are_held_for_each_copy(self) -> None:
        self.set(games=["Oak"])
        real, held = auto_copies.make_copy, []

        def make(*args: Any, **more: Any) -> Any:
            held.append(((self.state.lock_manager.current_lock() or {}).get("operation"), (self.root / "lock" / "device-operation.lock").is_file()))
            return real(*args, **more)

        with mock.patch.object(auto_copies, "make_copy", make):
            self.auto.run()
            self.finished()
        self.assertEqual(held, [("saves.auto", True)])
        self.assertIsNone(self.state.lock_manager.current_lock())

    def test_a_run_that_fails_is_shown_and_not_repeated_every_minute(self) -> None:
        self.set(games=["Oak"], every="open")
        auto_runs._note(self.tx, looked=0, asked=["Oak"])
        with mock.patch.object(auto_runs, "find_saves", side_effect=SafetyViolationError("Ludusavi could not list your saves")) as search:
            self.assertTrue(self.auto.tick())
            self.wait()
            self.assertFalse(self.auto.tick())
            search.assert_called_once()
        _, status = self.ask("/api/saves/auto")
        self.assertIn("could not list", status["run_problem"])
        self.assertTrue(status["reachable"])
        self.auto.not_before = 0.0  # a quarter of an hour later
        self.assertTrue(self.auto.tick())  # the look for "when the app opens" is still to come
        self.finished()
        self.assertEqual((self.made(), self.ask("/api/saves/auto")[1]["run_problem"]), (["Oak"], ""))

    def test_a_game_being_played_is_not_asked_about_every_minute(self) -> None:
        self.set(games=["Oak"])
        self.tx.playing = "game:Hades"
        self.assertTrue(self.auto.tick())
        self.finished()
        calls = self.tx.calls
        self.assertFalse(self.auto.tick())
        self.assertEqual(self.tx.calls, calls)
        self.assertGreater(self.auto.not_before - time.monotonic(), 9 * 60)

    def test_a_run_for_one_handheld_says_nothing_about_the_next(self) -> None:
        self.set(games=["Oak"])
        go, real = [False], auto_copies.make_copy

        def slow(*args: Any, **more: Any) -> Any:
            self.wait(lambda: go[0])
            return real(*args, **more)

        with mock.patch.object(auto_copies, "make_copy", slow):
            self.auto.run()
            self.wait(lambda: any(q["state"] == "running" for q in self.auto.queue))
            job, self.state.config.host = self.auto.job_id, "second.test"
            self.auto._handheld()
            go[0] = True
            self.wait(lambda: self.state.job_manager.get(job).status == "completed")
        self.assertEqual((self.auto.known, self.auto.queue, self.auto.problem), (None, [], ""))

    def test_two_runs_at_once_are_refused_and_a_game_can_be_skipped(self) -> None:
        self.set(games=["Birch", "Oak"])
        with self.state.lock_manager.acquire("mods.install", holder="test"):
            self.auto.run()  # each copy finds the app busy
            self.assertEqual({q["state"] for q in self.finished()["queue"]}, {"later"})
        go, real = [False], auto_copies.make_copy

        def slow(*args: Any, **more: Any) -> Any:
            self.wait(lambda: go[0])
            return real(*args, **more)

        with mock.patch.object(auto_copies, "make_copy", slow):
            self.auto.run(["Birch", "Oak"])
            self.wait(lambda: any(q["state"] == "running" for q in self.auto.queue))
            code, out = self.ask("/api/saves/auto/run", {})
            self.assertEqual((code, out["error"]), (400, "Automatic backups are already running."))
            waiting = next(q["game"] for q in self.auto.queue if q["state"] == "waiting")
            self.ask("/api/saves/auto/skip", {"game": waiting})
            go[0] = True
            queue = self.finished()["queue"]
        self.assertEqual({q["game"]: q["state"] for q in queue}[waiting], "skipped")
        self.assertEqual(len(self.made()), 1)


class DeleteTests(_AppCase):
    def fill(self) -> list[str]:
        now = int(time.time())
        return [self.copy(at=now - days * 86400) for days in (3, 2, 1)]

    def test_deleting_is_only_turned_on_after_saying_what_would_go(self) -> None:
        copies = self.fill()
        self.know_the_saves()
        for changes in ({"may_delete": True}, {"may_delete": True, "limit_mb": 1}):
            _, out = self.ask("/api/saves/auto", {"changes": changes})
            self.assertIn("confirm", out)
            self.assertFalse(auto_runs.read_state(self.tx)["settings"]["may_delete"])
        _, out = self.ask("/api/saves/auto", {"changes": {"may_delete": True}, "confirmed": True})
        self.assertTrue(out["settings"]["may_delete"])
        _, out = self.ask("/api/saves/auto", {"changes": {"limit_mb": 5}})  # may remove more than before
        self.assertIn("confirm", out)
        self.assertEqual(auto_runs.read_state(self.tx)["settings"]["limit_mb"], 0)
        _, out = self.ask("/api/saves/auto", {"changes": {"may_delete": False}})  # turning it off needs no question
        self.assertFalse(out["settings"]["may_delete"])
        self.assertEqual(sorted(p.name for p in self.backups.iterdir()), sorted(copies))

    def test_the_question_names_the_backups(self) -> None:
        copies = self.fill()
        self.set(limit_mb=1)
        with mock.patch.object(auto_runs, "plan_cleanup", lambda c, **k: real_plan(c, **{**k, "limit_bytes": 1})):
            _, out = self.ask("/api/saves/auto", {"changes": {"may_delete": True}})
        self.assertEqual([c["snapshot_id"] for c in out["confirm"]["could_delete"]], copies[:2])
        self.assertEqual(out["confirm"]["could_delete"][0]["game"], "Oak")
        self.assertEqual(len(self.made()), 3)

    def test_the_copies_on_this_computer_have_their_own_limit(self) -> None:
        import shutil

        copies = self.fill()
        self.know_the_saves()
        folder = _this_computers_saves(self.cfg, None)[0]
        shutil.copytree(self.backups, folder)
        with mock.patch.object(auto_backups, "plan_cleanup", lambda c, **k: real_plan(c, **{**k, "limit_bytes": 1})):
            _, out = self.ask("/api/saves/auto", {"changes": {"may_delete": True}, "here": True})
            self.assertEqual(len(out["confirm"]["could_delete"]), 2)
            self.assertEqual(self.auto._clean_up_here(self.cfg, self.scan())["removed"], [])
            _, out = self.ask("/api/saves/auto", {"changes": {"may_delete": True}, "here": True, "confirmed": True})
            self.assertEqual((out["here"]["may_delete"], out["settings"]["may_delete"]), (True, False))
            self.assertEqual(self.auto._clean_up_here(self.cfg, None)["removed"], [])  # not without the list of saves
            self.assertEqual(self.auto._clean_up_here(self.cfg, self.scan())["removed"], copies[:2])
        self.assertEqual([p.name for p in folder.iterdir()], copies[2:])
        self.assertEqual(removed_automatic_copies(folder.parent), set(copies[:2]))
        self.ask("/api/saves/auto", {"changes": {"limit_mb": 9}, "here": True, "confirmed": True})
        self.assertEqual(removed_automatic_copies(folder.parent), set(copies[:2]))  # kept when the settings change
        listing = {"snapshots": [{"snapshot_id": n, "kind": "automatic"} for n in copies]}
        self.assertEqual(set(copies_on_this_computer(listing, cfg=self.cfg)["state"]), {copies[2]})
        self.assertEqual(sorted(p.name for p in self.backups.iterdir()), sorted(copies))  # the handheld keeps its own

    def test_nonsense_from_the_page(self) -> None:
        for body in ({}, {"changes": {}}, {"changes": []}, {"changes": {"games": ["Oak"]}, "here": True}, {"changes": {"every": "x"}}):
            self.assertEqual(self.ask("/api/saves/auto", body)[0], 400)
        for path, body in (("/run", {"games": []}), ("/run", {"games": "Oak"}), ("/keep", {"snapshot_id": "x"}), ("/other", {})):
            self.assertEqual(self.ask("/api/saves/auto" + path, body)[0], 400)
        self.assertFalse(self.settings.exists())

    def test_keep_forever(self) -> None:
        name = self.copy()
        self.assertEqual(self.ask("/api/saves/auto/keep", {"snapshot_id": name, "forever": True}), (200, {"ok": True}))
        self.assertTrue(auto_copies.list_copies(self.tx)["copies"][0]["forever"])


class ModsTests(_AppCase):
    ROUTES = (
        ("/api/mods/toggle", "toggle_or_remove_mod_via_transport", {"mod_name": "Map", "action": "disable"}),
        ("/api/mods/profile-apply", "apply_mod_profile", {"profile_name": "P", "dry_run": False}),
        ("/api/mods/rollback", "rollback_mod_backup_via_transport", {"backup_id": "b", "dry_run": False}),
    )

    def change(self, path: str, name: str, body: dict[str, Any]) -> tuple[int, dict[str, Any], int]:
        """Ask for a mod change. Return the answer, and how many backups there were when the change began (-1: it did not)."""
        begun = [-1]

        def work(*_a: Any, **_k: Any) -> dict[str, Any]:
            begun[0] = len(self.made())
            return {"ok": True}

        with mock.patch.object(server, name, work):
            code, out = self.ask(path, {"game_name": "Oak", "install_dir": "C:/Games/Oak", "adapter": "generic", **body})
        return code, out, begun[0]

    def test_off_means_no_backup(self) -> None:
        for route in self.ROUTES:
            self.assertEqual(self.change(*route)[2], 0)

    def test_the_backup_comes_first(self) -> None:
        self.set(before_mods=True, mods_keep_days=30)
        for number, route in enumerate(self.ROUTES, 1):
            with self.subTest(route=route[0]):
                self.assertEqual(self.change(*route)[2], number)
                self.play_on()
        copy = auto_copies.list_copies(self.tx)["copies"][0]
        self.assertEqual((copy["reason"], copy["mods"]), ("mods", [{"name": "Map", "version": "1", "on": True}]))
        self.assertAlmostEqual(copy["keep_until"], time.time() + 30 * 86400, delta=60)

    def test_a_look_at_what_would_change_makes_none(self) -> None:
        self.set(before_mods=True)
        for path, name, body in self.ROUTES:
            self.assertEqual(self.change(path, name, {**body, "dry_run": True})[2], 0)

    def test_when_it_fails_nothing_is_changed_until_the_person_says_so(self) -> None:
        self.set(before_mods=True)
        for path, name, body in self.ROUTES:
            with self.subTest(path=path):
                code, out, begun = self.change(path, name, {**body, "game_name": "Maple"})
                self.assertEqual((code, out["backup_failed"], begun), (409, True, -1))
                self.assertEqual(self.change(path, name, {**body, "game_name": "Maple", "without_backup": True})[2], 0)
        self.tx.fail_in = "folders_in"
        self.assertEqual(self.change(*self.ROUTES[0])[2], -1)

    def test_a_staged_mod_stays_ready_when_the_backup_fails(self) -> None:
        self.set(before_mods=True)
        with mock.patch.object(self.state, "pop_staged_mod") as taken:
            code, out = self.ask("/api/mods/install-staged", {"stage_id": "s", "game_name": "Maple", "install_dir": "C:/Games/Maple"})
        self.assertEqual((code, out["backup_failed"]), (409, True))
        taken.assert_not_called()

    def test_mods_from_the_catalogue(self) -> None:
        body = {"game_name": "Oak", "install_dir": "C:/Games/Oak", "adapter": "generic", "mods": [{"stage_id": "s", "title": "Map"}]}
        self.set(before_mods=True)
        with mock.patch.object(self.state, "pop_staged_mod", return_value=None) as taken:
            code, out = self.ask("/api/mods/install-set", {**body, "game_name": "Maple"})
            self.assertEqual((code, out["backup_failed"]), (409, True))
            taken.assert_not_called()
            self.assertEqual(self.made(), [])
            code, _ = self.ask("/api/mods/install-set", body)
            self.assertEqual((code, self.made()), (200, ["Oak"]))

    def test_another_computer_turned_it_on(self) -> None:
        self.ask("/api/saves/auto")  # known here: off
        auto_runs.change_settings(self.tx, {"before_mods": True}, computer="Laptop")
        self.assertEqual(self.change(*self.ROUTES[0])[2], 1)

    def test_settings_that_cannot_be_read_do_not_count_as_off(self) -> None:
        self.settings.mkdir()
        for text in ('{"format": 1, "bef', '{"format": 2}'):
            (self.settings / "auto_backup.json").write_text(text)
            code, out, begun = self.change(*self.ROUTES[0])
            self.assertEqual((code, out["backup_failed"], begun), (409, True, -1))
            self.assertTrue(self.ask("/api/saves/auto?fresh=1")[1]["problem"])

    def test_a_busy_app_is_said_as_such(self) -> None:
        self.set(before_mods=True)
        with self.state.lock_manager.acquire("storage.move", holder="test"):
            code, out, begun = self.change(*self.ROUTES[0])
        self.assertEqual((code, "backup_failed" in out, begun), (409, False, -1))

    def test_which_mods_changed_since_a_backup(self) -> None:
        name = self.copy(mods=[{"name": "Map", "version": "1", "on": True}, {"name": "Old", "version": "", "on": True}])
        self.state._cached_overview = {"games": [{"name": "OAK™", "install_dir": "C:/Games/Oak", "adapter": "generic"}]}
        _, out = self.ask("/api/saves/auto/mods", {"snapshot_id": name})
        self.assertEqual(out["changed"], {"missing": ["Old"], "added": [], "other_version": []})
        for wrong in ("Auto_20200101_000000", "../x"):
            self.assertIsNone(self.ask("/api/saves/auto/mods", {"snapshot_id": wrong})[1]["changed"])


class CommandLineTests(_AppCase):
    def test_the_command_line_does_it_too(self) -> None:
        self.set(before_mods=True)
        done: list[tuple[str, int]] = []
        change = mock.Mock(side_effect=lambda *_a, **_k: done.append(("x", len(self.made()))) or {"ok": True})
        with (
            mock.patch.object(cli, "_build_transport", return_value=self.tx),
            mock.patch.object(cli, "_resolve_game_for_mods", return_value={"name": "Oak", "install_dir": "C:/Games/Oak"}) as game,
            mock.patch.object(cli, "toggle_or_remove_mod_via_transport", change), mock.patch.object(cli, "place_mod", change),
            mock.patch.object(cli, "rollback_mod_backup_via_transport", change),
            mock.patch.object(cli, "list_mod_backups", return_value={"backups": [{"backup_id": "b", "game_name": "Oak"}]}),
            contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()),
        ):
            for number, words in enumerate((
                ["toggle", "Map", "--action", "disable"], ["remove", "Map", "--apply"], ["install", "a.zip", "--folder", "Data", "--apply"], ["rollback", "b", "--apply"],
            ), 1):
                with self.subTest(words=words):
                    self.assertEqual(cli.main(["mods", *words]), 0)
                    self.assertEqual(done[-1][1], number)
                    self.play_on()
            for words in (["remove", "Map"], ["install", "a.zip", "--folder", "Data"], ["rollback", "b"]):  # only looks
                cli.main(["mods", *words])
            self.assertEqual(len(self.made()), 4)
            game.return_value = {"name": "Maple", "install_dir": ""}
            count = len(done)
            self.assertNotEqual(cli.main(["mods", "remove", "Map", "--apply"]), 0)
            self.assertEqual(len(done), count)
            self.assertEqual(cli.main(["mods", "remove", "Map", "--apply", "--without-backup"]), 0)
            self.assertEqual(len(done), count + 1)


class PreviewTests(_AppCase):
    demo = True

    def test_everything_can_be_tried_and_nothing_leaves_the_app(self) -> None:
        before = _photo(self.root)
        _, status = self.ask("/api/saves/auto")
        self.assertEqual(status["settings"]["games"], ["Stardew Valley"])
        with mock.patch.object(time, "sleep", lambda _s: None):
            _, out = self.ask("/api/saves/auto", {"changes": {"games": ["Hades", "Celeste"], "every": "3h"}})
            self.assertEqual(out["settings"]["every"], "3h")
            self.assertIn("confirm", self.ask("/api/saves/auto", {"changes": {"may_delete": True}})[1])
            self.assertEqual(self.ask("/api/saves/auto/run", {})[0], 200)
        self.wait()
        self.assertEqual({q["state"] for q in self.ask("/api/saves/auto")[1]["queue"]}, {"done"})
        self.assertEqual(self.ask("/api/saves/auto/keep", {"snapshot_id": "Auto_sample", "forever": True})[0], 200)
        self.assertEqual(self.tx.calls, 0)
        changed = {k for k, v in _photo(self.root).items() if before.get(k) != v}
        self.assertFalse([k for k in changed if Path(k).parts[0] != "computer"], changed)


real_plan = auto_runs.plan_cleanup
