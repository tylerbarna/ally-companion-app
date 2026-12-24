"""The copy of the play sessions on this computer: complete, without doubles, and readable while the handheld is asleep."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from typing import Any

from ally_companion.config import CompanionConfig
from ally_companion.features import playtime_store as store
from ally_companion.transport.base import CommandResult

NOW = 1_790_000_000
HEADER = '{"format": 1, "log": "first"}'


def session(number: int, **more: Any) -> dict[str, Any]:
    start = NOW - 1_000_000 + number * 5000
    return {
        "id": f"s{number}", "game": "Celeste", "store": "steam", "store_id": "504230", "start": start, "end": start + 3600,
        "seconds": 3500, "source": "tracker", "utc_offset": 60, **more,
    }


class Handheld:
    """Runs the handheld's part for real, in a folder of its own."""

    mode_name = "remote_ssh"

    def __init__(self, home: Path) -> None:
        self.home, self.data = home, home / "playtime"
        self.data.mkdir(parents=True)
        self.log, self.state = self.data / "sessions.jsonl", self.data / "state.json"
        self.asleep = False
        self.answers: list[dict[str, Any]] = []

    def write(self, *lines: Any, end: str = "\n") -> None:
        with open(self.log, "a", encoding="utf-8", newline="") as fh:
            fh.write("\n".join(line if isinstance(line, str) else json.dumps(line) for line in lines) + end)

    def run_python(self, script: str, timeout: int = 30) -> CommandResult:
        if self.asleep:
            return CommandResult(255, "", "ssh: connect to host handheld port 22: Operation timed out")
        env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home), "ALLY_COMPANION_CONFIG_DIR": str(self.home)}
        done = subprocess.run(
            [sys.executable, "-B", "-"], input=script, env=env, capture_output=True, text=True, encoding="utf-8", timeout=90, check=False
        )
        if done.returncode == 0:
            self.answers.append(json.loads(done.stdout))
        return CommandResult(done.returncode, done.stdout, done.stderr)


class PlaytimeStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.handheld = Handheld(self.root / "handheld")
        self.mine = self.root / "computer"
        self.cfg = CompanionConfig(host="ally.test")
        self.copy = self.mine / "synced" / "ally.test" / "playtime.json"

    def read(self, now: float = NOW, *, handheld: Any = "here") -> dict[str, Any]:
        transport = self.handheld if handheld == "here" else handheld
        return store.read_playtime(transport, cfg=self.cfg, config_directory=self.mine, now=now)

    def ids(self, answer: dict[str, Any]) -> list[str]:
        return [s["id"] for s in answer["sessions"]]

    def test_only_new_lines_are_fetched(self) -> None:
        self.handheld.write(HEADER, *(session(i) for i in range(50)))
        first = self.read()
        self.assertEqual((len(first["sessions"]), first["new_sessions"], first["from_copy"], first["note"]), (50, 50, False, ""))
        self.assertEqual(first["sessions"][0], session(0))
        self.handheld.write(session(50), session(51))
        second = self.read()
        self.assertEqual((len(second["sessions"]), second["new_sessions"]), (52, 2))
        self.assertEqual(self.handheld.answers[-1]["text"].count("\n"), 2)
        self.assertEqual(self.read()["new_sessions"], 0)
        self.assertEqual(self.handheld.answers[-1]["text"], "")

    def test_a_long_list_comes_in_pieces(self) -> None:
        self.handheld.write(HEADER, *(session(i, game="Pokémon 🎮") for i in range(40)))
        with unittest.mock.patch.object(store, "CHUNK_BYTES", 1000):
            answer = self.read()
        self.assertGreater(len(self.handheld.answers), 5)
        self.assertEqual((len(answer["sessions"]), answer["sessions"][0]["game"]), (40, "Pokémon 🎮"))

    def test_the_copy_answers_while_the_handheld_sleeps(self) -> None:
        self.handheld.asleep = True
        nothing = self.read()
        self.assertEqual((nothing["ok"], nothing["sessions"], nothing["from_copy"], nothing["age_seconds"]), (True, [], True, None))
        self.assertIn("No play time was fetched to this computer yet.", nothing["note"])
        self.assertFalse(self.copy.exists())
        self.handheld.asleep = False
        self.handheld.write(HEADER, session(1))
        self.read()
        saved = self.copy.read_bytes()
        self.handheld.asleep = True
        later = self.read(NOW + 3 * 3600 + 5)
        self.assertEqual((self.ids(later), later["from_copy"], later["age_seconds"], later["fetched_at"]), (["s1"], True, 10805, NOW))
        self.assertIn("could not be reached", later["note"])
        self.assertIn("This is what was known 3 hours ago.", later["note"])
        self.assertEqual(self.ids(self.read(handheld=None)), ["s1"])
        self.assertEqual(self.copy.read_bytes(), saved)

    def test_a_connection_that_breaks_halfway_changes_nothing(self) -> None:
        self.handheld.write(HEADER, *(session(i) for i in range(20)))
        real, calls = self.handheld.run_python, []

        def breaks(script: str, timeout: int = 30) -> CommandResult:
            calls.append(script)
            return real(script) if len(calls) < 3 else CommandResult(255, "", "Connection reset by peer")

        with unittest.mock.patch.object(store, "CHUNK_BYTES", 500):
            with unittest.mock.patch.object(self.handheld, "run_python", breaks):
                self.assertEqual((self.read()["sessions"], self.copy.exists()), ([], False))
            self.assertEqual(len(self.read()["sessions"]), 20)

    def test_the_session_in_progress_is_replaced_by_the_finished_one(self) -> None:
        self.handheld.write(HEADER)
        playing = session(5, seconds=600)
        self.handheld.state.write_text(json.dumps(
            {"format": 1, "open": {"steam:504230": {**playing, "up": 5.5}}, "waiting": [session(4)], "periods": [[NOW - 9000.5, NOW]]}
        ), encoding="utf-8")
        answer = self.read()
        self.assertEqual([(s["id"], s["seconds"]) for s in answer["sessions"]], [("s4", 3500), ("s5", 600)])
        self.assertEqual(answer["tracked"], [[NOW - 9000.5, NOW]])
        self.assertEqual(answer["new_sessions"], 0)
        self.handheld.write(session(5))  # written, but the helper was stopped before it could note that
        self.assertEqual([(s["id"], s["seconds"]) for s in self.read()["sessions"]], [("s4", 3500), ("s5", 3500)])

    def test_damaged_lines_are_skipped_and_counted(self) -> None:
        self.handheld.write(HEADER, session(1), '{"id": "half', "\x00\x00", "[]", {**session(2), "end": "soon"}, session(3))
        self.handheld.write(session(4), end="")  # just being written
        answer = self.read()
        self.assertEqual((self.ids(answer), answer["damaged_lines"]), (["s1", "s3"], 4))
        self.handheld.write("")
        answer = self.read()
        self.assertEqual((self.ids(answer), answer["damaged_lines"]), (["s1", "s3", "s4"], 4))

    def test_impossible_sessions_are_left_out(self) -> None:
        good = session(1)
        self.assertEqual(store.clean_session({**good, "extra": 1}), good)
        self.assertEqual(store.clean_session({**good, "seconds": 9999}), {**good, "seconds": 3600})
        self.assertIsNone((store.clean_session({**good, "utc_offset": "x"}) or good)["utc_offset"])
        self.assertEqual((store.clean_session({**good, "source": "playnite"}) or {})["source"], "playnite")
        for wrong in (
            {"id": ""}, {"game": ""}, {"end": good["start"]}, {"start": 5}, {"seconds": 0}, {"seconds": -5},
            {"end": float("nan")}, {"end": 1e300}, {"start": None},
        ):
            self.assertIsNone(store.clean_session({**good, **wrong}), wrong)

    def test_sources_do_not_replace_each_other(self) -> None:
        merged = store.merge_sessions([session(1)], [session(1), session(1, source="playnite"), session(0)])
        self.assertEqual([(s["id"], s["source"]) for s in merged], [("s0", "tracker"), ("s1", "tracker"), ("s1", "playnite")])

    def test_sessions_deleted_on_the_handheld_stay_and_a_new_list_is_read_from_its_start(self) -> None:
        self.handheld.write(HEADER, *(session(i) for i in range(5)))
        self.handheld.state.write_text(json.dumps({"format": 1, "periods": [[NOW - 900, NOW - 800]]}), encoding="utf-8")
        self.read()
        self.handheld.log.unlink()
        self.handheld.write('{"format": 1, "log": "other"}', *(session(i) for i in range(3, 20)))
        self.handheld.state.write_text(json.dumps({"format": 1, "periods": [[NOW - 850, NOW - 700], [NOW - 9, NOW]]}), encoding="utf-8")
        answer = self.read()
        self.assertEqual((self.ids(answer), answer["new_sessions"]), ([f"s{i}" for i in range(20)], 15))
        self.assertEqual(answer["tracked"], [[NOW - 900, NOW - 700], [NOW - 9, NOW]])
        self.handheld.log.unlink()
        self.assertEqual(len(self.read()["sessions"]), 20)

    def test_a_damaged_copy_is_kept_and_everything_is_fetched_again(self) -> None:
        self.handheld.write(HEADER, session(1), session(2))
        self.read()
        for broken in (b'{"format": 1, "sess', b"[]", b'{"format": 1}'):
            self.copy.write_bytes(broken)
            self.assertEqual(self.ids(self.read()), ["s1", "s2"])
            aside = list(self.copy.parent.glob("playtime.damaged-*.json"))
            self.assertEqual([p.read_bytes() for p in aside], [broken])
            aside[0].unlink()

    def test_a_copy_from_a_newer_version_is_left_alone(self) -> None:
        self.handheld.write(HEADER, session(1))
        self.copy.parent.mkdir(parents=True)
        self.copy.write_bytes(b'{"format": 2, "sessions": "in another way"}')
        answer = self.read()
        self.assertEqual(self.ids(answer), ["s1"])
        self.assertIn("newer version", answer["note"])
        self.handheld.asleep = True
        self.assertEqual(self.ids(self.read()), [])
        self.assertEqual(self.copy.read_bytes(), b'{"format": 2, "sessions": "in another way"}')

    def test_newer_files_on_the_handheld_are_not_guessed_at(self) -> None:
        self.handheld.write(HEADER, session(1))
        self.read()
        self.handheld.write('{"format": 2, "log": "first"}', session(2))
        answer = self.read()
        self.assertEqual((self.ids(answer), answer["from_copy"]), (["s1"], True))
        self.assertIn("Update the app on this computer.", answer["note"])

    def test_every_handheld_has_a_copy_of_its_own_and_it_can_be_deleted(self) -> None:
        self.handheld.write(HEADER, session(1))
        self.read()
        other = store.read_playtime(None, cfg=CompanionConfig(host="other.test"), config_directory=self.mine, now=NOW)
        self.assertEqual(other["sessions"], [])
        before = {p.name: p.read_bytes() for p in self.handheld.data.iterdir()}
        self.assertTrue(store.delete_copy(cfg=self.cfg, config_directory=self.mine))
        self.assertFalse(store.delete_copy(cfg=self.cfg, config_directory=self.mine))
        self.assertEqual({p.name: p.read_bytes() for p in self.handheld.data.iterdir()}, before, "the handheld is never changed")

    def test_how_old(self) -> None:
        for seconds, text in ((5, "just now"), (60, "1 minute ago"), (7300, "2 hours ago"), (3 * 86400, "3 days ago")):
            self.assertEqual(store.age_text(seconds), text)


if __name__ == "__main__":
    unittest.main()
