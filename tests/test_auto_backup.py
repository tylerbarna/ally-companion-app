"""Automatic backups: when a game is due, and that no copy goes that somebody may still need."""

from __future__ import annotations

import random
import unittest
from typing import Any

from ally_companion.features.auto_backup import DAY, HOUR, clock_problem, games_due, plan_cleanup

NOW = 1_800_000_000


def _copy(name: str, game: str, days_old: float, size: int = 100, **more: Any) -> dict[str, Any]:
    return {
        "snapshot_id": name, "game": game, "at": NOW - days_old * DAY, "bytes": size,
        "reason": "schedule", "keep_until": None, "forever": False, "complete": True, **more,
    }


class WhenTests(unittest.TestCase):
    def _due(self, modified_ago: float, backed_up_ago: float | None, every: str = "day", **more: Any) -> tuple[list[str], dict[str, str]]:
        last = {} if backed_up_ago is None else {"Balatro": int(NOW - backed_up_ago)}
        due, waiting = games_due([{"name": "Balatro", "modified": NOW - modified_ago}], ["Balatro"], last, every=every, now=NOW, **more)
        return [d.game for d in due], waiting

    def test_a_game_is_due_when_it_changed_and_its_time_has_come(self) -> None:
        self.assertEqual(self._due(HOUR, None)[0], ["Balatro"])
        self.assertEqual(self._due(HOUR, 2 * DAY)[0], ["Balatro"])
        for modified, last, every, more, why in (
            (3 * DAY, 2 * DAY, "day", {}, "Nothing changed"),
            (HOUR, 5 * HOUR, "day", {}, "when its time comes"),
            (HOUR, 2 * DAY, "day", {"running": ["Balatro"]}, "is running"),
            (HOUR, None, "day", {"running": ["Balatro"]}, "is running"),
            (HOUR, 2 * DAY, "open", {}, "when its time comes"),
        ):
            with self.subTest(why=why, every=every):
                due, waiting = self._due(modified, last, every, **more)
                self.assertEqual(due, [])
                self.assertIn(why, waiting["Balatro"])
        self.assertEqual(self._due(HOUR, 2 * HOUR, "open", just_opened=True)[0], ["Balatro"])

    def test_a_missed_time_is_made_up_for_once(self) -> None:
        self.assertEqual(self._due(HOUR, 30 * DAY, "3h")[0], ["Balatro"])

    def test_a_backup_from_the_future_does_not_stop_new_ones(self) -> None:
        self.assertEqual(self._due(HOUR, -400 * DAY)[0], ["Balatro"])

    def test_only_chosen_games_and_the_least_protected_first(self) -> None:
        saves = [{"name": n, "modified": NOW} for n in ("A", "B", "C", "Not chosen")]
        due, waiting = games_due(saves, ["A", "B", "C", "Gone"], {"A": NOW - 3 * DAY, "B": NOW - 9 * DAY}, every="day", now=NOW)
        self.assertEqual([d.game for d in due], ["C", "B", "A"])
        self.assertEqual(list(waiting), ["Gone"])


class CleanupTests(unittest.TestCase):
    def test_the_oldest_go_first_and_only_as_many_as_needed(self) -> None:
        copies = [_copy(f"c{d}", "Balatro", d) for d in range(6)]
        plan = plan_cleanup(copies, limit_bytes=350, may_delete=True, now=NOW)
        self.assertEqual(plan["delete"], ["c5", "c4", "c3"])
        self.assertEqual((plan["frees_bytes"], plan["still_over_by"], plan["over_limit"]), (300, 0, True))

    def test_only_warning_deletes_nothing(self) -> None:
        plan = plan_cleanup([_copy(f"c{d}", "Balatro", d) for d in range(6)], limit_bytes=350, may_delete=False, now=NOW)
        self.assertEqual((plan["delete"], plan["could_delete"], plan["over_limit"]), ([], ["c5", "c4", "c3"], True))
        self.assertEqual(plan_cleanup([_copy("a", "X", 1)], limit_bytes=0, may_delete=True, now=NOW)["could_delete"], [])

    def test_what_always_stays(self) -> None:
        copies = [
            _copy("newest", "Balatro", 1, 500),
            _copy("forever", "Balatro", 90, forever=True),
            _copy("until later", "Balatro", 5, reason="mods", keep_until=NOW + DAY),
            _copy("by hand", "Balatro", 80, reason="hand"),
            _copy("unknown", "Balatro", 80, reason=None),
            _copy("from the future", "Balatro", -3, complete=False),
            _copy("half, but all there is", "Hades", 50, complete=False),
        ]
        plan = plan_cleanup(copies, limit_bytes=1, may_delete=True, now=NOW)
        self.assertEqual(plan["delete"], [])
        self.assertEqual(plan["still_over_by"], plan["total_bytes"] - 1)

    def test_a_damaged_newer_copy_does_not_replace_the_good_one(self) -> None:
        plan = plan_cleanup([_copy("good", "Balatro", 9), _copy("half", "Balatro", 1, complete=False)], limit_bytes=1, may_delete=True, now=NOW)
        self.assertEqual(plan["delete"], [])
        halves = [_copy(n, "Balatro", age, complete=False, files=files) for n, age, files in (("a", 9, 5), ("b", 8, 7), ("c", 1, 6))]
        self.assertEqual(plan_cleanup(halves, limit_bytes=1, may_delete=True, now=NOW)["delete"], ["a"])  # c holds less than b
        halves.append(_copy("good", "Balatro", 0.5))
        self.assertEqual(plan_cleanup(halves, limit_bytes=1, may_delete=True, now=NOW)["delete"], ["a", "b", "c"])

    def test_a_date_in_the_future_does_not_push_out_the_real_newest(self) -> None:
        copies = [_copy("future", "Balatro", -300), _copy("newest", "Balatro", 1), _copy("old", "Balatro", 5)]
        self.assertEqual(plan_cleanup(copies, limit_bytes=1, may_delete=True, now=NOW)["delete"], ["old"])

    def test_a_copy_from_before_a_mod_goes_after_its_day(self) -> None:
        copies = [
            _copy("over", "Balatro", 8, reason="mods", keep_until=NOW - 1), _copy("now", "Balatro", 1),
            _copy("over, but the only one", "Hades", 8, reason="mods", keep_until=NOW - 1),
        ]
        self.assertEqual(plan_cleanup(copies, limit_bytes=0, may_delete=True, now=NOW)["delete"], ["over"])

    def test_a_wrong_clock_deletes_nothing(self) -> None:
        for now, other, seen, words in (
            (NOW, NOW + 2 * DAY, NOW, "differ"), (NOW, NOW - 3650 * DAY, NOW, "differ"),
            (NOW - 5 * DAY, None, NOW, "set back"), (NOW + 3650 * DAY, None, NOW, "clock jumped"),
        ):
            trouble = clock_problem(now, other, seen)
            self.assertIn(words, trouble)
            copies = [_copy("old", "Balatro", 9, reason="mods", keep_until=NOW - 1), _copy("older", "Balatro", 20), _copy("now", "Balatro", 1)]
            plan = plan_cleanup(copies, limit_bytes=1, may_delete=True, now=now, clock_trouble=trouble)
            self.assertEqual((plan["delete"], plan["note"]), ([], trouble))
        self.assertEqual(clock_problem(NOW, NOW + 60, NOW - 20 * DAY), "")
        self.assertEqual(clock_problem(NOW, None, 0), "")

    def test_whatever_happens_every_game_keeps_its_newest_good_copy(self) -> None:
        dice = random.Random(114)
        for _ in range(3000):
            copies = [
                _copy(
                    f"c{n}", dice.choice("ABC"), dice.uniform(-2, 60), dice.randrange(1, 500), complete=dice.random() < 0.7,
                    forever=dice.random() < 0.1, reason=dice.choice(["schedule", "mods", "hand"]),
                    keep_until=dice.choice([None, NOW - dice.uniform(0, 9) * DAY, NOW + dice.uniform(0, 9) * DAY]),
                )
                for n in range(dice.randrange(0, 12))
            ]
            gone = set(plan_cleanup(copies, limit_bytes=dice.choice([0, 1, 300, 1500]), may_delete=True, now=NOW)["delete"])
            for game in {c["game"] for c in copies}:
                mine = [c for c in copies if c["game"] == game]
                good = [c for c in mine if c["complete"]]
                kept = [c for c in mine if c["snapshot_id"] not in gone]
                self.assertTrue(kept)
                if good:
                    self.assertIn(max(good, key=lambda c: c["at"]), kept)
            for copy in copies:
                if copy["snapshot_id"] in gone:
                    self.assertFalse(copy["forever"] or copy["reason"] == "hand" or (copy["keep_until"] or 0) > NOW)


if __name__ == "__main__":
    unittest.main()
