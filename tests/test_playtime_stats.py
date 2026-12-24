"""Play time numbers, compared with a slow count of every single second."""

from __future__ import annotations

import json
import random
import statistics
import time
import unittest
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from ally_companion.features.playtime_stats import OVERLAP_NOTE, game_key, playtime_stats

HOUR = 3600
DAY = 24 * HOUR


def at(text: str, offset: int = 0) -> int:
    """Return the moment at which a clock with this offset shows the time."""
    return int(datetime.fromisoformat(text).replace(tzinfo=timezone(timedelta(minutes=offset))).timestamp())


def session(start: int, end: int, game: str = "Celeste", *, seconds: int | None = None, offset: int | None = 0, store: str = "steam") -> dict[str, Any]:
    return {
        "id": f"{game}{start}", "game": game, "store": store, "store_id": game.lower(), "start": start, "end": end,
        "seconds": end - start if seconds is None else seconds, "source": "tracker", "utc_offset": offset,
    }


NOW = at("2026-12-23T15:00:00")


def count_every_second(sessions: list[dict[str, Any]], low: int, high: int) -> dict[str, Any]:
    """The slow way: walk through every second of the range (on the handheld's clock) and note who played."""
    playing: dict[int, list[int]] = defaultdict(list)
    for number, s in enumerate(sessions):
        for second in range(s["start"], s["end"]):
            if low <= second + s["utc_offset"] * 60 < high:
                playing[second].append(number)

    def played(s: dict[str, Any], second: int) -> int:
        length = s["end"] - s["start"]
        return (second + 1 - s["start"]) * s["seconds"] // length - (second - s["start"]) * s["seconds"] // length

    hours, games, each = Counter(), Counter(), Counter()
    piece: Counter[int] = Counter()
    label: tuple[Any, ...] = ()

    def close_piece() -> None:
        if piece:
            most = max(piece, key=lambda n: (piece[n], -sessions[n]["start"]))
            hours[label[1][label[0].index(most)]] += piece[most]
            for key in {game_key(sessions[n]) for n in piece}:
                games[key] += max(piece[n] for n in piece if game_key(sessions[n]) == key)

    # Seconds with the same games in the same hour belong together: only there it is decided who played the most.
    previous = None
    for second in sorted(playing):
        here = (tuple(playing[second]), tuple((second + sessions[n]["utc_offset"] * 60) // HOUR for n in playing[second]))
        if here != label or previous != second - 1:
            close_piece()
            piece.clear()
            label = here
        for n in playing[second]:
            amount = played(sessions[n], second)
            piece[n] += amount
            each[n] += amount
        previous = second
    close_piece()
    return {"hours": hours, "games": games, "each": {n: s for n, s in each.items() if s}}


class SlowCountTests(unittest.TestCase):
    def _compare(self, sessions: list[dict[str, Any]], low: int, high: int) -> None:
        slow = count_every_second(sessions, low, high)
        fast = playtime_stats(sessions, now=NOW, preset="custom", start=low, end=high)
        by_day, by_weekday, by_hour = Counter(), [0] * 7, [0] * 24
        grid = [[0] * 24 for _ in range(7)]
        for hour, seconds in slow["hours"].items():
            shown = datetime.fromtimestamp(hour * HOUR, timezone.utc)
            by_day[shown.date().isoformat()] += seconds
            by_weekday[shown.weekday()] += seconds
            by_hour[shown.hour] += seconds
            grid[shown.weekday()][shown.hour] += seconds
        self.assertEqual({d["date"]: d["seconds"] for d in fast["by_day"] if d["seconds"]}, {d: s for d, s in by_day.items() if s})
        self.assertEqual((fast["by_weekday"], fast["by_hour"], fast["by_weekday_hour"]), (by_weekday, by_hour, grid))
        self.assertEqual(fast["total_seconds"], sum(slow["hours"].values()))
        self.assertEqual({g["key"]: g["seconds"] for g in fast["games"]}, {k: s for k, s in slow["games"].items() if s})
        self.assertEqual(fast["sessions"], len(slow["each"]))
        self.assertEqual(fast["days_played"], sum(1 for s in by_day.values() if s))
        lengths = defaultdict(list)
        for number, seconds in slow["each"].items():
            lengths[game_key(sessions[number])].append(seconds)
        for game in fast["games"]:
            own = lengths[game["key"]]
            self.assertEqual((game["sessions"], game["longest"]["seconds"]), (len(own), max(own)))
            self.assertEqual(game["median_seconds"], round(statistics.median(own)))
        self._adds_up(fast)

    def _adds_up(self, out: dict[str, Any]) -> None:
        total = out["total_seconds"]
        self.assertEqual(sum(d["seconds"] for d in out["by_day"]), total)
        self.assertEqual(sum(out["by_weekday"]), total)
        self.assertEqual(sum(out["by_hour"]), total)
        self.assertEqual(sum(map(sum, out["by_weekday_hour"])), total)
        self.assertEqual(sum(g["seconds"] for g in out["games"]), total + out["overlap_seconds"])
        self.assertEqual(out["games_seconds"], total + out["overlap_seconds"])
        self.assertEqual(sum(g["sessions"] for g in out["games"]), out["sessions"])
        self.assertEqual(sum(b["sessions"] for b in out["session_lengths"]), out["sessions"])
        if out["games"]:
            self.assertAlmostEqual(sum(g["share"] for g in out["games"]), 1)
        self.assertGreaterEqual(out["overlap_seconds"], 0)
        json.dumps(out, allow_nan=False)

    def test_random_sessions_match_the_slow_count(self) -> None:
        rng = random.Random(20261223)
        base = at("2026-12-01T00:00:00")
        for trial in range(60):
            sessions = []
            for number in range(rng.randint(0, 14)):
                start = base + rng.randrange(3 * DAY)
                length = rng.choice((1, 7, 600, 5 * HOUR, 30 * HOUR))
                end = start + rng.randint(1, length)
                seconds = end - start if trial % 2 else rng.randint(1, end - start)
                made = session(start, end, rng.choice("ABC"), seconds=seconds, offset=rng.choice((0, 0, 60, -300, 330)))
                sessions.append({**made, "id": str(number)})
            low = base + rng.randrange(DAY)
            with self.subTest(trial=trial):
                self._compare(sessions, low, low + rng.randint(1, 3 * DAY))

    def test_twenty_thousand_sessions_are_fast(self) -> None:
        rng = random.Random(1)
        sessions, start = [], at("2016-01-01T00:00:00")
        for _ in range(20_000):
            start += rng.randint(600, 7 * HOUR)
            length = rng.randint(120, 5 * HOUR)
            sessions.append(session(start, start + length, f"Game {rng.randrange(200)}", seconds=length - 60, offset=60))
        began = time.process_time()
        out = playtime_stats(sessions, now=start + DAY, utc_offset=60, preset="all")
        took = time.process_time() - began
        self._adds_up(out)
        self.assertEqual(out["sessions"], 20_000)
        self.assertLess(took, 3, "far below a second here, but test computers can be slow")
        print(f"20,000 sessions took {took:.2f} seconds.")


class RangeTests(unittest.TestCase):
    def test_a_session_over_midnight_is_shared_out(self) -> None:
        out = playtime_stats([session(at("2026-12-22T22:30:00"), at("2026-12-23T01:15:00"))], now=NOW)
        self.assertEqual({d["date"]: d["seconds"] for d in out["by_day"] if d["seconds"]}, {"2026-12-22": 5400, "2026-12-23": 4500})
        self.assertEqual((out["by_hour"][22], out["by_hour"][23], out["by_hour"][0], out["by_hour"][1]), (1800, 3600, 3600, 900))
        self.assertEqual((out["by_weekday_hour"][1][23], out["by_weekday_hour"][2][0]), (3600, 3600))
        self.assertEqual((out["sessions"], out["days_played"]), (1, 2))
        today = playtime_stats([session(at("2026-12-22T22:30:00"), at("2026-12-23T01:15:00"))], now=NOW, preset="today")
        self.assertEqual((today["total_seconds"], today["games"][0]["longest"]["seconds"]), (4500, 4500))
        self.assertEqual(today["previous"]["seconds"], 0, "22:30 is later than 15:00 yesterday")

    def test_presets(self) -> None:
        for preset, first, days in (
            ("today", "2026-12-23", 1), ("7d", "2026-12-17", 7), ("30d", "2026-11-24", 30), ("month", "2026-12-01", 23),
            ("year", "2026-01-01", 357), ("all", "2020-05-05", 2424),
        ):
            out = playtime_stats([session(at("2020-05-05T12:00:00"), at("2020-05-05T13:00:00"))], now=NOW, preset=preset)["range"]
            self.assertEqual((out["first_day"], out["last_day"], out["days"]), (first, "2026-12-23", days), preset)
            self.assertEqual(out["until"], NOW)
        out = playtime_stats([], now=NOW, utc_offset=600, preset="today")["range"]
        self.assertEqual((out["first_day"], out["from"]), ("2026-12-24", at("2026-12-24T00:00:00", 600)))

    def test_custom_days_and_moments(self) -> None:
        sessions = [session(at(f"2026-12-{day}T10:00:00", 60), at(f"2026-12-{day}T11:00:00", 60), offset=60) for day in ("01", "02", "03")]
        out = playtime_stats(sessions, now=NOW, utc_offset=60, preset="custom", start="2026-12-01", end="2026-12-02")
        self.assertEqual((out["sessions"], out["range"]["days"], out["range"]["last_day"]), (2, 2, "2026-12-02"))
        half = playtime_stats(
            sessions, now=NOW, utc_offset=60, preset="custom", start=at("2026-12-01T10:30:00", 60), end=at("2026-12-02T10:10:00", 60)
        )
        self.assertEqual(half["total_seconds"], 1800 + 600)
        for wrong in ({"start": "2026-12-02", "end": "2026-12-01"}, {"start": "2026-12-02"}, {"preset": "decade"}):
            with self.assertRaises(ValueError):
                playtime_stats([], now=NOW, **{"preset": "custom", **wrong})

    def test_days_follow_the_clock_that_the_player_saw(self) -> None:
        # The same evening hour in summer and in winter stays the same hour, wherever the reader is.
        summer = session(at("2026-07-10T21:00:00", 120), at("2026-07-10T22:00:00", 120), offset=120)
        winter = session(at("2026-12-10T21:00:00", 60), at("2026-12-10T22:00:00", 60), offset=60)
        out = playtime_stats([summer, winter], now=NOW, utc_offset=60, preset="year")
        self.assertEqual(out["by_hour"][21], 7200)
        unknown = session(at("2026-12-10T21:00:00", 60), at("2026-12-10T22:00:00", 60), offset=None)
        self.assertEqual(playtime_stats([unknown], now=NOW, utc_offset=60, preset="year")["by_hour"][21], 3600)

    def test_the_hour_that_comes_twice_in_autumn_is_no_overlap(self) -> None:
        first = session(at("2026-10-25T02:10:00", 120), at("2026-10-25T02:50:00", 120), "A", offset=120)
        second = session(at("2026-10-25T02:10:00", 60), at("2026-10-25T02:50:00", 60), "B", offset=60)
        out = playtime_stats([first, second], now=NOW, utc_offset=60, preset="year")
        self.assertEqual((out["total_seconds"], out["overlap_seconds"], out["by_hour"][2]), (4800, 0, 4800))

    def test_filters(self) -> None:
        sessions = [session(NOW - 9000, NOW - 8000, "A"), session(NOW - 7000, NOW - 5000, "B", store="gog")]
        self.assertEqual(playtime_stats(sessions, now=NOW, games=["steam:a"])["total_seconds"], 1000)
        self.assertEqual(playtime_stats(sessions, now=NOW, stores=["gog"])["total_seconds"], 2000)
        self.assertEqual(playtime_stats(sessions, now=NOW, games=[])["total_seconds"], 0)


class NumbersTests(unittest.TestCase):
    def test_two_games_at_once_count_once_in_the_total(self) -> None:
        sessions = [session(NOW - 4 * HOUR, NOW - 2 * HOUR, "A"), session(NOW - 3 * HOUR, NOW - HOUR, "B")]
        out = playtime_stats(sessions, now=NOW, preset="today")
        self.assertEqual((out["total_seconds"], out["games_seconds"], out["overlap_seconds"]), (3 * HOUR, 4 * HOUR, HOUR))
        self.assertEqual((out["overlap_note"], [g["seconds"] for g in out["games"]]), (OVERLAP_NOTE, [2 * HOUR, 2 * HOUR]))
        one = playtime_stats(sessions[:1], now=NOW, preset="today")
        self.assertEqual((one["overlap_seconds"], one["overlap_note"]), (0, ""))

    def test_the_same_game_from_two_sources_counts_once(self) -> None:
        mine = session(NOW - 4 * HOUR, NOW - 2 * HOUR)
        other = {**session(NOW - 4 * HOUR - 60, NOW - 2 * HOUR), "source": "playnite"}
        out = playtime_stats([mine, other], now=NOW, preset="today")
        self.assertEqual((out["total_seconds"], out["games"][0]["seconds"], out["overlap_seconds"]), (7260, 7260, 0))

    def test_one_game(self) -> None:
        lengths = (600, 1200, 6000)
        sessions = [session(NOW - (n + 1) * DAY, NOW - (n + 1) * DAY + length) for n, length in enumerate(lengths)]
        out = playtime_stats(sessions, now=NOW)
        game = out["games"][0]
        self.assertEqual(
            {k: game[k] for k in ("seconds", "sessions", "average_seconds", "median_seconds", "last_played", "share")},
            {"seconds": 7800, "sessions": 3, "average_seconds": 2600, "median_seconds": 1200, "last_played": NOW - DAY + 600, "share": 1},
        )
        self.assertEqual(game["longest"], {"seconds": 6000, "start": NOW - 3 * DAY, "date": "2026-12-20"})
        self.assertEqual([b["sessions"] for b in out["session_lengths"]], [1, 1, 0, 1, 0, 0])
        self.assertEqual(out["busiest_day"], {"date": "2026-12-20", "seconds": 6000})
        self.assertEqual((out["first_session"]["start"], out["last_session"]["end"]), (NOW - 3 * DAY, NOW - DAY + 600))

    def test_streaks(self) -> None:
        def streaks(*days: str) -> tuple[int, int]:
            made = [session(at(f"2026-12-{d}T10:00:00"), at(f"2026-12-{d}T11:00:00")) for d in days]
            out = playtime_stats(made, now=NOW, preset="today")["streaks"]
            return out["current_days"], out["longest_days"]

        self.assertEqual(streaks("23", "22", "21"), (3, 3))
        self.assertEqual(streaks("22", "21", "10", "11", "12", "13"), (2, 4), "today is not over yet")
        self.assertEqual(streaks("21", "20"), (0, 2))
        self.assertEqual(streaks(), (0, 0))
        night = session(at("2026-12-20T23:00:00"), at("2026-12-22T01:00:00"))
        self.assertEqual(playtime_stats([night], now=NOW)["streaks"], {"current_days": 3, "longest_days": 3})

    def test_the_period_before_is_as_long_and_as_late_in_the_day(self) -> None:
        sessions = [
            session(NOW - HOUR, NOW),
            session(at("2026-12-22T14:30:00"), at("2026-12-22T15:30:00")),  # half of it was after this time of day
        ]
        before = playtime_stats(sessions, now=NOW, preset="today")["previous"]
        self.assertEqual((before["from"], before["to"]), (at("2026-12-22T00:00:00"), at("2026-12-22T15:00:00")))
        self.assertEqual((before["seconds"], before["difference_seconds"], before["change"]), (1800, 1800, 1.0))
        for preset in ("7d", "30d", "month", "year"):
            out = playtime_stats(sessions, now=NOW, preset=preset)
            self.assertEqual(out["previous"]["to"] - out["previous"]["from"], out["range"]["until"] - out["range"]["from"])
            self.assertLessEqual(out["previous"]["to"], out["range"]["from"])
            self.assertIsNone(out["previous"]["change"])
        self.assertIsNone(playtime_stats(sessions, now=NOW, preset="all")["previous"])

    def test_how_much_was_tracked_at_all(self) -> None:
        self.assertIsNone(playtime_stats([], now=NOW)["coverage"])
        periods = [[NOW - 5 * HOUR, NOW - 3 * HOUR], [NOW - 4 * HOUR, NOW - 2 * HOUR], [NOW - 40 * DAY, NOW - 39 * DAY]]
        out = playtime_stats([], now=NOW, preset="today", tracked=periods)
        self.assertEqual(out["coverage"], {"seconds": 3 * HOUR, "share": 0.2, "since": NOW - 40 * DAY})
        self.assertEqual(out["previous"]["tracked_share"], 0)
        self.assertEqual(playtime_stats([], now=NOW, tracked=[])["coverage"], {"seconds": 0, "share": 0, "since": None})

    def test_nothing_played(self) -> None:
        for preset in ("today", "7d", "30d", "month", "year", "all"):
            out = playtime_stats([], now=NOW, preset=preset)
            self.assertEqual((out["total_seconds"], out["games"], out["first_session"], out["busiest_day"]), (0, [], None, None))
            json.dumps(out)

    def test_a_session_from_a_clock_that_ran_ahead_is_only_in_everything(self) -> None:
        ahead = [session(NOW + 50 * DAY, NOW + 50 * DAY + 600)]
        self.assertEqual(playtime_stats(ahead, now=NOW, preset="year")["total_seconds"], 0)
        self.assertEqual(playtime_stats(ahead, now=NOW, preset="all")["total_seconds"], 600)


if __name__ == "__main__":
    unittest.main()
