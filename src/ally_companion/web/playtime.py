"""Answers the Playtime page: whether play time is counted on the handheld, and the numbers for the chosen range."""

from __future__ import annotations

import contextlib
import random
import threading
import time
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any

from ..config import CompanionConfig
from ..features.playtime_stats import game_key, playtime_stats
from ..features.playtime_store import delete_copy, read_playtime
from ..features.playtime_tracker import (
    game_list,
    tracker_status,
    turn_off,
    turn_on,
    update_game_list,
)
from ..features.storage import list_installed_games
from ..jobs import ProgressReporter
from ..safety import SafetyViolationError

if TYPE_CHECKING:
    from .server import ConsoleState

# The page asks about once a minute while it is open. Another window, or a quick look at another page, asks no more often.
ASK_SECONDS = 50
# While nothing is counted, nothing can be new, except that another computer turned it on.
ASK_WHILE_OFF_SECONDS = 5 * 60
TELL_AGAIN_SECONDS = 6 * 3600
TELL_WHILE_OFF_SECONDS = 30 * 60
_FIRST_DAY, _LAST_DAY = date(2000, 1, 1), date(2100, 1, 1)
_PROBLEMS = (OSError, RuntimeError, ValueError)


def _who(cfg: CompanionConfig) -> str:
    return f"{cfg.active_device_id}|{cfg.host}|{cfg.resolved_mode()}"


def _wanted(query: Mapping[str, list[str]]) -> dict[str, Any]:
    """Read the range and the filters from the address the page asked for."""
    def first(name: str) -> str:
        return (query.get(name) or [""])[0].strip()

    preset = first("preset") or "7d"
    wanted: dict[str, Any] = {"preset": preset, "games": query.get("game"), "stores": query.get("store")}
    try:
        wanted["utc_offset"] = max(-14 * 60, min(14 * 60, int(first("utc_offset") or 0)))
        if preset == "custom":
            days = [date.fromisoformat(first(name)) for name in ("start", "end")]
            if not all(_FIRST_DAY <= day < _LAST_DAY for day in days):
                raise ValueError
            wanted["start"], wanted["end"] = (day.isoformat() for day in days)
    except ValueError:
        raise SafetyViolationError("Choose the first and the last day, between the years 2000 and 2099.") from None
    return wanted


class Playtime:
    """One per app. ``tracker`` is what the handheld in ``known_for`` said last about counting."""

    def __init__(self, state: ConsoleState) -> None:
        self.state = state
        self.follows_games = False  # set while the app really runs, so that the handheld learns about new games
        self._guard = threading.RLock()
        self._asking = threading.Lock()
        self._told: dict[str, tuple[list[dict[str, str]], bool, float]] = {}
        self._telling = False
        self._made_up: dict[str, Any] | None = None
        self._forget("")

    def _forget(self, handheld: str) -> None:
        self.tracker: dict[str, Any] | None = None
        self.known_for = handheld
        self.problem = ""
        self.asked_at: float | None = None
        self.job_id = ""

    def _demo(self) -> bool:
        return self.state.demo_mode and self.state.transport_override is None

    def _handheld(self) -> tuple[CompanionConfig, Any]:
        with self.state._config_lock:
            cfg = self.state.config_snapshot()
            transport = self.state.make_transport()
        with self._guard:
            if self.known_for != _who(cfg):
                self._forget(_who(cfg))
        return cfg, transport

    def _learn(self, cfg: CompanionConfig, tracker: dict[str, Any] | None, problem: str = "") -> None:
        with self._guard:
            if self.known_for != _who(cfg):
                return  # another handheld was chosen meanwhile
            self.tracker, self.problem = tracker or self.tracker, problem
            told = self._told.get(self.known_for)
            if tracker and told and tracker["on"] != told[1]:
                del self._told[self.known_for]  # it was turned on or off on another computer

    def working(self) -> bool:
        job = self.state.job_manager.get(self.job_id) if self.job_id else None
        return job is not None and job.status in ("queued", "running")

    # Turning it on and off

    def switch(self, on: bool, *, delete_data: bool = False) -> dict[str, Any]:
        """Begin to turn counting on or off on the handheld, in the background."""
        demo = self._demo()
        cfg, transport = self._handheld()
        if self.working():
            raise SafetyViolationError("Play time is already being turned on or off.")

        def work(rep: ProgressReporter) -> dict[str, Any]:
            if demo:
                made_up = self._demo_state()
                made_up["on"] = on
                if delete_data:
                    made_up["sessions"] = []
                return {"ok": True, "on": on, "preview": True}
            if on:
                rep.update(pct=10, message="Looking at your games")
                games = list_installed_games(transport, preferred_data_root=cfg.data_root).get("games") or []
                if not games:
                    raise SafetyViolationError("The app could not read which games are installed. Wake the handheld, then try again.")
                rep.update(pct=40, message="Turning play time on")
                tracker = turn_on(transport, games)
                self._remember_told(_who(cfg), game_list(games), on=True)
            else:
                rep.update(pct=40, message="Turning play time off")
                turn_off(transport, delete_data=delete_data)
                if delete_data:
                    delete_copy(cfg=cfg)
                tracker = tracker_status(transport)
            self._learn(cfg, tracker)
            return {"ok": True, "on": tracker["on"]}

        job = self.state.job_manager.submit("playtime.on" if on else "playtime.off", work)
        self.job_id = job.job_id
        return job.to_dict()

    # New games

    def _remember_told(self, who: str, games: list[dict[str, str]], *, on: bool) -> None:
        with self._guard:
            self._told[who] = (games, on, time.monotonic() + (TELL_AGAIN_SECONDS if on else TELL_WHILE_OFF_SECONDS))

    def games_changed(self, cfg: CompanionConfig, transport: Any, installed: list[dict[str, Any]]) -> threading.Thread | None:
        """Tell the handheld in the background which games there are now, if that is new. Whoever calls this never waits."""
        games = game_list(installed)
        if not self.follows_games or self._demo() or not games:  # an empty list may only mean that it could not be read
            return None
        who = _who(cfg)
        with self._guard:
            known, on, until = self._told.get(who, ([], True, 0.0))
            if self._telling or (time.monotonic() < until and (not on or known == games)):
                return None
            self._telling = True

        def tell() -> None:
            try:
                with contextlib.suppress(*_PROBLEMS):  # the next refresh is another chance
                    told = update_game_list(transport, installed)
                    self._remember_told(who, games, on=told["on"])
                    if told["outdated"]:
                        turn_on(transport, installed, updating=True)  # this app brings a better helper, and Playtime is on already
            finally:
                self._telling = False

        thread = threading.Thread(target=tell, name="ally-playtime-games", daemon=True)
        thread.start()
        return thread

    # Answers for the page

    def _ask(self, cfg: CompanionConfig, transport: Any, *, now: bool) -> None:
        """Fetch what is new, unless that was just done. An answer that does not come is noted, not raised."""
        if not self._asking.acquire(blocking=False):
            return  # another window is asking
        try:
            with self._guard:
                off = self.tracker is not None and not self.tracker["on"] and not self.problem
                pause = ASK_WHILE_OFF_SECONDS if off else ASK_SECONDS
                if not now and self.asked_at is not None and time.monotonic() - self.asked_at < pause:
                    return
                self.asked_at = time.monotonic()
            # Every question needs a connection of its own, which takes about a second, so they go out together.
            with ThreadPoolExecutor(2) as pool:
                tracker = pool.submit(tracker_status, transport)
                sessions = pool.submit(read_playtime, transport, cfg=cfg)
            problem = ""
            if sessions.exception() is not None:
                problem = f"The play time could not be saved on this computer. {sessions.exception()}"
            elif sessions.result()["from_copy"]:
                problem = str(sessions.result()["problem"])
            if isinstance(tracker.exception(), _PROBLEMS):
                self._learn(cfg, None, str(tracker.exception()))
            else:
                self._learn(cfg, tracker.result(), problem)
        finally:
            self._asking.release()

    def status(self, query: Mapping[str, list[str]]) -> dict[str, Any]:
        """Return the switch and the numbers. With ``fresh`` the handheld is asked, with ``now`` also if that just happened."""
        wanted = _wanted(query)
        if self._demo():
            made_up = self._demo_state()
            return {
                "ok": True, "known": True, "reachable": True, "problem": "", "working": self.working(), "job_id": self.job_id,
                "on": made_up["on"], "running": made_up["on"], "outdated": False, "playing": [], "fetched_at": time.time(), "note": "",
                **self._numbers(self.state.playnite.sessions(self.state.config, made_up["sessions"]), made_up["tracked"], wanted),
            }
        cfg, transport = self._handheld()
        if "fresh" in query and (cfg.host or cfg.resolved_mode() == "local_handheld") and not self.working():
            self._ask(cfg, transport, now="now" in query)
        copy = read_playtime(None, cfg=cfg)
        with self._guard:
            tracker, problem, asked = dict(self.tracker or {}), self.problem, self.asked_at is not None
        reachable = asked and not problem
        damaged = copy["damaged_lines"]
        notes = [copy["problem"]] + ([f"{damaged} damaged {'entry was' if damaged == 1 else 'entries were'} left out."] if damaged else [])
        return {
            "ok": True, "known": bool(tracker), "asked": asked, "reachable": reachable,
            "problem": problem or str(tracker.get("problem") or ""), "working": self.working(), "job_id": self.job_id,
            "on": bool(tracker.get("on")), "running": reachable and bool(tracker.get("running")),
            "outdated": bool(tracker.get("outdated")), "playing": tracker.get("playing") or [] if reachable else [],
            "fetched_at": copy["fetched_at"], "note": " ".join(n for n in notes if n),
            **self._numbers(self.state.playnite.sessions(cfg, copy["sessions"]), copy["tracked"], wanted),
        }

    @staticmethod
    def _numbers(sessions: list[dict[str, Any]], tracked: list[list[float]], wanted: dict[str, Any]) -> dict[str, Any]:
        games = {game_key(s): {"key": game_key(s), "game": s["game"], "store": s["store"]} for s in sessions}
        try:
            stats = playtime_stats(sessions, now=time.time(), tracked=tracked, **wanted) if sessions else None
        except ValueError as exc:
            raise SafetyViolationError(str(exc)) from exc
        return {
            "games": sorted(games.values(), key=lambda g: (g["game"].lower(), g["key"])),
            "stores": sorted({s["store"] for s in sessions}),
            "stats": stats,
            "imported": stats is not None and any(
                s["source"] == "playnite" and s["end"] > stats["range"]["from"] and s["start"] < stats["range"]["to"] for s in sessions
            ),
        }

    # Preview Mode: nothing leaves this program

    def _demo_state(self) -> dict[str, Any]:
        with self._guard:
            if self._made_up is None:
                sessions = demo_sessions()
                self._made_up = {"on": True, "sessions": sessions, "tracked": [[sessions[0]["start"] - 3600, time.time() + 7 * 86400]]}
            return self._made_up


def demo_sessions() -> list[dict[str, Any]]:
    """Made-up evenings and weekends of the last five months, always the same ones counted back from today."""
    dice = random.Random(130)
    # Name, store, its number, how often it is chosen, minutes at a time, first and last week in which it is played.
    games = (
        ("Stardew Valley", "steam", "413150", 5, 70, 21, 0),
        ("Cyberpunk 2077", "steam", "1091500", 6, 110, 9, 0),
        ("Hades", "xbox", "Hades", 4, 45, 22, 6),
        ("Balatro", "steam", "2379780", 5, 25, 14, 0),
        ("Halo Infinite", "xbox", "HaloInfinite", 2, 55, 18, 3),
        ("Sleeping Dogs", "gog", "1207659", 2, 80, 12, 8),
    )
    now = datetime.now().astimezone()
    sessions = []
    for days_ago in range(150, -1, -1):
        day = (now - timedelta(days=days_ago)).replace(minute=0, second=0, microsecond=0)
        weekend = day.weekday() >= 5
        if dice.random() > (0.9 if weekend else 0.6):
            continue
        hour = dice.choice((10, 11, 14, 15) if weekend else (7, 12, 18, 19, 20))
        for _ in range(dice.choice((1, 2, 3) if weekend else (1, 1, 2))):
            there = [g for g in games if g[5] * 7 >= days_ago >= g[6] * 7]
            name, store, store_id, _often, minutes, _first, _last = dice.choices(there, [g[3] for g in there])[0]
            length = round(max(5.0, dice.gauss(minutes, minutes * 0.45)) * 60)
            start = day.replace(hour=min(hour, 23)) + timedelta(minutes=dice.randrange(50))
            hour = min(23, (start + timedelta(seconds=length)).hour + dice.choice((1, 2, 4)))
            if start + timedelta(seconds=length) > now or (sessions and start.timestamp() < sessions[-1]["end"]):
                continue
            begin, offset = int(start.timestamp()), start.utcoffset()
            sessions.append({
                "id": f"sample-{len(sessions)}", "game": name, "store": store, "store_id": store_id, "start": begin, "end": begin + length,
                "seconds": length - dice.randrange(0, 240), "source": "tracker",
                "utc_offset": int(offset.total_seconds() // 60) if offset is not None else None,
            })
    return sessions


__all__ = ["Playtime", "demo_sessions"]
