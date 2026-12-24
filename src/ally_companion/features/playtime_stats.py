"""Numbers about play time, worked out from a list of sessions. Nothing here reads a file or a clock.

Days and hours are those the handheld's clock showed while playing: every session brings its own ``utc_offset``. So an
evening in winter stays an evening when looked at in summer. All times are whole seconds, so all sums are exact.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from collections.abc import Callable, Iterable
from datetime import date
from typing import Any

PRESETS = ("today", "7d", "30d", "month", "year", "all", "custom")
HOUR = 3600
DAY = 24 * HOUR
_FIRST_DAY = date(1970, 1, 1).toordinal()
# From, up to, in minutes. The last one has no end.
_LENGTHS = ((0, 15), (15, 30), (30, 60), (60, 120), (120, 240), (240, None))
OVERLAP_NOTE = "Some games ran at the same time. That time counts for each of them, but only once in the total."


def _date(day: int) -> str:
    return date.fromordinal(_FIRST_DAY + day).isoformat()


def _day(value: date) -> int:
    return value.toordinal() - _FIRST_DAY


def game_key(session: dict[str, Any]) -> str:
    return f"{session['store']}:{session['store_id'] or session['game']}"


class _Part:
    """The part of one session inside the range. ``shift`` turns a moment into the time on the handheld's clock."""

    __slots__ = ("_length", "_seconds", "_start", "end", "key", "seconds", "session", "shift", "start")

    def __init__(self, session: dict[str, Any], shift: int, low: int | None, high: int | None) -> None:
        self.session, self.shift, self.key = session, shift, game_key(session)
        self._start, self._length = session["start"], session["end"] - session["start"]
        self._seconds = min(session["seconds"], self._length)
        self.start = self._start if low is None else max(self._start, low - shift)
        self.end = session["end"] if high is None else min(session["end"], high - shift)
        self.seconds = self.between(self.start, self.end) if self.start < self.end else 0

    def between(self, start: int, end: int) -> int:
        # Pauses are not known one by one, so the played time is spread evenly. Neighboring pieces always add up.
        at, length, seconds = self._start, self._length, self._seconds
        return (end - at) * seconds // length - (start - at) * seconds // length

    def hour_starts(self) -> range:
        """Return the moments inside this part at which a new hour begins on the handheld's clock."""
        return range((self.start + self.shift) // HOUR * HOUR + HOUR - self.shift, self.end, HOUR)

    def hour_of(self, moment: int) -> int:
        return (moment + self.shift) // HOUR


def _shift(session: dict[str, Any], utc_offset: int) -> int:
    own = session.get("utc_offset")
    return (own if isinstance(own, int) else utc_offset) * 60


def _count(parts: list[_Part]) -> tuple[dict[int, int], dict[tuple[str, int], int]]:
    """Return the seconds for each hour, no minute twice, and the seconds for each game in each hour."""
    by_hour: dict[int, int] = defaultdict(int)
    by_game: dict[tuple[str, int], int] = defaultdict(int)
    parts = sorted(parts, key=lambda p: p.start)
    at = 0
    while at < len(parts):
        first, end, after = parts[at], parts[at].end, at + 1
        while after < len(parts) and parts[after].start < end:
            end = max(end, parts[after].end)
            after += 1
        # If two played equally much, the clock of the one that began first says which hour it was.
        together, at = sorted(parts[at:after], key=lambda p: p.session["start"]), after
        if len(together) == 1:
            moment = first.start
            for border in (*first.hour_starts(), first.end):
                by_hour[first.hour_of(moment)] += first.between(moment, border)
                by_game[first.key, first.hour_of(moment)] += first.between(moment, border)
                moment = border
            continue
        # Cut at every border of every session. In each piece the most played one counts, for its game and for the total.
        borders = sorted({b for p in together for b in (p.start, p.end, *p.hour_starts())})
        place = {border: i for i, border in enumerate(borders)}
        most: dict[int, tuple[int, int]] = {}
        most_of_game: dict[tuple[str, int], tuple[int, int]] = {}
        for part in together:
            for i in range(place[part.start], place[part.end]):
                seconds = part.between(borders[i], borders[i + 1])
                here = (seconds, part.hour_of(borders[i]))
                if i not in most or seconds > most[i][0]:
                    most[i] = here
                if (part.key, i) not in most_of_game or seconds > most_of_game[part.key, i][0]:
                    most_of_game[part.key, i] = here
        for seconds, hour in most.values():
            by_hour[hour] += seconds
        for (key, _), (seconds, hour) in most_of_game.items():
            by_game[key, hour] += seconds
    return by_hour, by_game


def _in_range(chosen: list[tuple[dict[str, Any], int]], low: int, high: int) -> list[_Part]:
    parts = (
        _Part(session, shift, low, high)
        for session, shift in chosen
        if session["start"] + shift < high and session["end"] + shift > low
    )
    return [p for p in parts if p.seconds > 0]


def _edge(value: str | float, shift: int, *, last: bool = False) -> int:
    """Turn a chosen day, or a moment in seconds since 1970, into time on the clock. A last day counts as a whole."""
    if isinstance(value, str):
        return (_day(date.fromisoformat(value)) + last) * DAY
    return int(value) + shift


def _range(
    preset: str, start: str | float | None, end: str | float | None, now: int, shift: int, chosen: list[tuple[dict[str, Any], int]]
) -> tuple[int, int]:
    today = now // DAY
    if preset == "custom":
        if start is None or end is None:
            raise ValueError("Choose the first and the last day.")
        low, high = _edge(start, shift), _edge(end, shift, last=True)
        if low >= high:
            raise ValueError("The first day is after the last day.")
        return low, high
    if preset == "all":
        # A session from a clock that ran ahead is not left out of everything.
        first = min((s["start"] + own for s, own in chosen), default=now) // DAY
        final = max((s["end"] + own - 1 for s, own in chosen), default=now) // DAY
        return min(first, today) * DAY, (max(final, today) + 1) * DAY
    here = date.fromordinal(_FIRST_DAY + today)
    begins = {
        "today": today,
        "7d": today - 6,
        "30d": today - 29,
        "month": _day(here.replace(day=1)),
        "year": _day(here.replace(month=1, day=1)),
    }
    if preset not in begins:
        raise ValueError(f"Unknown time range: {preset}")
    return begins[preset] * DAY, (today + 1) * DAY


def _covered(tracked: Iterable[Iterable[float]], low: int, high: int) -> int:
    """Return how many seconds between two moments lie in at least one of the periods."""
    total, at = 0, low
    for start, end in sorted((int(a), int(b)) for a, b in tracked):
        start, end = max(start, at), min(end, high)
        if start < end:
            total += end - start
            at = end
    return total


def _streaks(chosen: list[tuple[dict[str, Any], int]], today: int) -> dict[str, int]:
    days: set[int] = set()
    for session, shift in chosen:
        whole = _Part(session, shift, None, None)
        for day in range((whole.start + shift) // DAY, (whole.end + shift - 1) // DAY + 1):
            if day not in days and whole.between(max(whole.start, day * DAY - shift), min(whole.end, (day + 1) * DAY - shift)):
                days.add(day)
    longest = run = 0
    before = None
    for day in sorted(days):
        run = run + 1 if before == day - 1 else 1
        longest, before = max(longest, run), day
    # A day that is not over yet does not end a streak.
    day = today if today in days else today - 1
    current = 0
    while day - current in days:
        current += 1
    return {"current_days": current, "longest_days": longest}


def _about(part: _Part) -> dict[str, Any]:
    return {
        "key": part.key,
        "game": part.session["game"],
        "store": part.session["store"],
        "start": part.start,
        "end": part.end,
        "date": _date((part.start + part.shift) // DAY),
        "seconds": part.seconds,
    }


def _favorites(by_game: dict[tuple[str, int], int], names: dict[str, str], groups: int, group_of: Callable[[int], int]) -> list[dict[str, Any] | None]:
    """Return the most played game of each group of hours, such as each weekday."""
    sums: list[dict[str, int]] = [defaultdict(int) for _ in range(groups)]
    for (key, hour), seconds in by_game.items():
        sums[group_of(hour)][key] += seconds
    best = [max(one, key=lambda key: (one[key], names[key]), default=None) for one in sums]
    return [
        {"key": key, "game": names[key], "seconds": one[key]} if key is not None and one[key] else None
        for key, one in zip(best, sums, strict=True)
    ]


def _games(parts: list[_Part], by_game: dict[str, int]) -> list[dict[str, Any]]:
    groups: dict[str, list[_Part]] = defaultdict(list)
    for part in parts:
        groups[part.key].append(part)
    everything = sum(by_game.values())
    out = []
    for key, own in groups.items():
        latest = max(own, key=lambda p: p.end)
        longest = _about(max(own, key=lambda p: (p.seconds, p.start)))
        out.append({
            "key": key,
            "game": latest.session["game"],
            "store": latest.session["store"],
            "store_id": latest.session["store_id"],
            "seconds": by_game[key],
            "sessions": len(own),
            "average_seconds": round(by_game[key] / len(own)),
            "median_seconds": round(statistics.median(p.seconds for p in own)),
            "longest": {k: longest[k] for k in ("seconds", "start", "date")},
            "last_played": latest.end,
            "share": by_game[key] / everything,
        })
    return sorted(out, key=lambda g: (-g["seconds"], g["game"].lower(), g["key"]))


def playtime_stats(
    sessions: Iterable[dict[str, Any]],
    *,
    now: float,
    utc_offset: int = 0,
    preset: str = "7d",
    start: str | float | None = None,
    end: str | float | None = None,
    games: Iterable[str] | None = None,
    stores: Iterable[str] | None = None,
    tracked: Iterable[Iterable[float]] | None = None,
) -> dict[str, Any]:
    """Return everything the statistics page shows, ready for JSON.

    ``utc_offset`` (minutes) is where the reader is: it decides which day is today, and is used for sessions without one of
    their own. ``start`` and ``end`` are for "custom": days such as "2026-12-24", the last one included, or moments in
    seconds since 1970. ``games`` takes the ``key`` of each game. ``tracked`` are the periods in which the helper ran.
    """
    here = utc_offset * 60
    clock = int(now) + here
    wanted_games = None if games is None else set(games)
    wanted_stores = None if stores is None else set(stores)
    chosen = [
        (s, _shift(s, utc_offset))
        for s in sessions
        if s["end"] > s["start"]
        and (wanted_games is None or game_key(s) in wanted_games)
        and (wanted_stores is None or s["store"] in wanted_stores)
    ]
    low, high = _range(preset, start, end, clock, here, chosen)
    parts = _in_range(chosen, low, high)
    by_hour, by_game_hour = _count(parts)
    by_game: dict[str, int] = defaultdict(int)
    for (key, _), seconds in by_game_hour.items():
        by_game[key] += seconds
    total, all_games = sum(by_hour.values()), sum(by_game.values())
    most_played = _games(parts, by_game)
    names = {g["key"]: g["game"] for g in most_played}

    days = dict.fromkeys(range(low // DAY, (high - 1) // DAY + 1), 0)
    grid = [[0] * 24 for _ in range(7)]
    for hour, seconds in by_hour.items():
        day, hour_of_day = divmod(hour, 24)
        days[day] += seconds
        grid[(day + 3) % 7][hour_of_day] += seconds  # 1 January 1970 was a Thursday
    played = [day for day, seconds in days.items() if seconds]
    busiest = max(played, key=lambda day: (days[day], day), default=None)

    lengths = [0] * len(_LENGTHS)
    for part in parts:
        lengths[sum(part.seconds >= up_to * 60 for _, up_to in _LENGTHS if up_to is not None)] += 1

    # The rest of today has not happened yet, so it is not held against today or this month.
    until = max(low, min(high, clock))
    before = None
    if preset != "all" and until > low:
        back = -((low - until) // DAY) * DAY  # whole days, so that mornings are compared with mornings
        earlier = _in_range(chosen, low - back, until - back)
        seconds = sum(_count(earlier)[0].values())
        before = {
            "from": low - back - here,
            "to": until - back - here,
            "seconds": seconds,
            "sessions": len(earlier),
            "difference_seconds": total - seconds,
            "change": (total - seconds) / seconds if seconds else None,
        }
    coverage = None
    if tracked is not None:
        periods = [tuple(p) for p in tracked]
        covered = _covered(periods, low - here, until - here)
        coverage = {
            "seconds": covered,
            "share": covered / (until - low) if until > low else 0.0,
            "since": min((int(p[0]) for p in periods), default=None),
        }
        if before:
            before["tracked_share"] = _covered(periods, before["from"], before["to"]) / (until - low)

    return {
        "range": {
            "preset": preset,
            "from": low - here,
            "to": high - here,
            "until": until - here,
            "first_day": _date(low // DAY),
            "last_day": _date((high - 1) // DAY),
            "days": len(days),
        },
        "total_seconds": total,
        "games_seconds": all_games,
        "overlap_seconds": all_games - total,
        "overlap_note": OVERLAP_NOTE if all_games > total else "",
        "sessions": len(parts),
        "days_played": len(played),
        "games": most_played,
        "by_day": [{"date": _date(day), "seconds": seconds} for day, seconds in days.items()],
        "by_weekday": [sum(row) for row in grid],
        "by_hour": [sum(column) for column in zip(*grid, strict=True)],
        "by_weekday_hour": grid,
        # The game that was played most on each weekday, and at night, in the morning, in the afternoon and in the evening.
        "favorite_by_weekday": _favorites(by_game_hour, names, 7, lambda hour: (hour // 24 + 3) % 7),
        "favorite_by_time": _favorites(by_game_hour, names, 4, lambda hour: hour % 24 // 6),
        "session_lengths": [
            {"from_minutes": a, "to_minutes": b, "sessions": count} for (a, b), count in zip(_LENGTHS, lengths, strict=True)
        ],
        "streaks": _streaks(chosen, clock // DAY),
        "first_session": _about(min(parts, key=lambda p: p.start)) if parts else None,
        "last_session": _about(max(parts, key=lambda p: p.end)) if parts else None,
        "busiest_day": None if busiest is None else {"date": _date(busiest), "seconds": days[busiest]},
        "previous": before,
        "coverage": coverage,
    }


__all__ = ["OVERLAP_NOTE", "PRESETS", "game_key", "playtime_stats"]
