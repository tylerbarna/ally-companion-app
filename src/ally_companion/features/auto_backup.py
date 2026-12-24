"""Automatic save backups: which games are due, and which old copies may go. Only decides; it never touches a file.

Every copy is a dictionary with ``snapshot_id``, ``game``, ``at`` (seconds), ``bytes``, ``reason`` ("schedule" or
"mods"), ``keep_until`` (seconds, or None for as long as there is room), ``forever`` and ``complete``.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

HOUR = 3600
DAY = 24 * HOUR
EVERY_CHOICES = {"open": 0, "3h": 3 * HOUR, "12h": 12 * HOUR, "day": DAY, "week": 7 * DAY}
KEEP_DAYS_CHOICES = (1, 7, 30, 0)  # 0 is forever
CLOCK_SLACK = 2 * HOUR
LONG_ABSENCE = 45 * DAY


@dataclass(frozen=True)
class Due:
    game: str
    reason: str


def games_due(
    saves: Iterable[dict[str, Any]],
    chosen: Iterable[str],
    last_backup: dict[str, int],
    *,
    every: str,
    now: float,
    just_opened: bool = False,
    running: Iterable[str] = (),
) -> tuple[list[Due], dict[str, str]]:
    """Return the games to back up now, the longest unprotected first, and why each other chosen game waits."""
    if every not in EVERY_CHOICES:
        raise ValueError(f"Unknown choice: {every}")
    wanted, busy = set(chosen), set(running)
    due: list[tuple[float, Due]] = []
    waiting: dict[str, str] = {}
    found = set()
    for game in saves:
        name = game["name"]
        if name not in wanted:
            continue
        found.add(name)
        last = last_backup.get(name, 0)
        if last > now + CLOCK_SLACK:
            last = 0  # made while the clock was wrong, so it says nothing about how old it is
        if last and game.get("modified", 0) <= last:
            waiting[name] = "Nothing changed since the last backup."
        elif name in busy:
            waiting[name] = "The game is running. It is backed up after you close it."
        elif last and (now - last < EVERY_CHOICES[every] or (every == "open" and not just_opened)):
            waiting[name] = "It is backed up when its time comes."
        else:
            due.append((last, Due(name, "First backup" if not last else "Changed since the last backup")))
    for name in wanted - found:
        waiting[name] = "No saves were found for this game."
    return [d for _, d in sorted(due, key=lambda pair: (pair[0], pair[1].game.lower()))], waiting


def clock_problem(now: float, other_clock: float | None, last_seen: float) -> str:
    """Say why nothing may be deleted by age right now, or return ""."""
    if other_clock is not None and abs(now - other_clock) > DAY:
        return "The clocks of the computer and the handheld differ by more than a day, so no old backup is removed."
    if last_seen and now < last_seen - CLOCK_SLACK:
        return "The clock was set back, so no old backup is removed."
    if last_seen and now - last_seen > LONG_ABSENCE:
        return "The app was not used for a long time, or the clock jumped. Old backups are looked at again next time."
    return ""


def plan_cleanup(
    copies: Iterable[dict[str, Any]],
    *,
    limit_bytes: int,
    may_delete: bool,
    now: float,
    clock_trouble: str = "",
) -> dict[str, Any]:
    """Decide which automatic copies may go. Everything that is not clearly an old automatic copy stays.

    The newest complete copy of every game always stays, and so does a copy that is kept forever or until a day
    that has not come yet. If that is more than the limit, the answer says so and nothing else is given up.
    """
    known = list(copies)
    newest: dict[str, dict[str, Any]] = {}
    for copy in known:
        if copy.get("complete") and (copy["game"] not in newest or copy["at"] > newest[copy["game"]]["at"]):
            newest[copy["game"]] = copy
    safe_ids = {c["snapshot_id"] for c in newest.values()}
    # A date in the future comes from a wrong clock. Such a copy stays, but the newest with a believable date does too.
    for game in newest:
        dated = [c for c in known if c["game"] == game and c.get("complete") and c["at"] <= now]
        if dated:
            safe_ids.add(max(dated, key=lambda c: c["at"])["snapshot_id"])

    def replaced(copy: dict[str, Any]) -> bool:
        """Whether a newer copy can stand in for this one. One with a file missing does so only for another like it."""
        return any(
            other["game"] == copy["game"] and copy["at"] < other["at"] <= now
            and (other.get("complete") or (not copy.get("complete") and other.get("files", 0) >= copy.get("files", 0)))
            for other in known
        )

    def may_go(copy: dict[str, Any]) -> bool:
        return (
            copy["snapshot_id"] not in safe_ids
            and (copy.get("complete") or replaced(copy))
            and copy.get("reason") in ("schedule", "mods")
            and not copy.get("forever")
            and copy["at"] <= now
        )

    total = sum(int(c["bytes"]) for c in known)
    gone: list[dict[str, Any]] = []
    if not clock_trouble:
        gone = [c for c in known if may_go(c) and c.get("keep_until") is not None and c["keep_until"] <= now]
    left = total - sum(int(c["bytes"]) for c in gone)
    over = bool(limit_bytes) and left > limit_bytes
    if over and not clock_trouble:
        rest = [c for c in known if may_go(c) and c.get("keep_until") is None]
        for copy in sorted(rest, key=lambda c: (c["at"], c["snapshot_id"])):
            if left <= limit_bytes:
                break
            gone.append(copy)
            left -= int(copy["bytes"])
    over_by = max(0, left - limit_bytes) if limit_bytes else 0
    return {
        "delete": [c["snapshot_id"] for c in gone] if may_delete else [],
        "could_delete": [c["snapshot_id"] for c in gone],
        "frees_bytes": sum(int(c["bytes"]) for c in gone),
        "total_bytes": total,
        "over_limit": bool(limit_bytes) and total > limit_bytes,
        "still_over_by": over_by,
        "note": clock_trouble,
    }


__all__ = ["DAY", "EVERY_CHOICES", "HOUR", "KEEP_DAYS_CHOICES", "Due", "clock_problem", "games_due", "plan_cleanup"]
