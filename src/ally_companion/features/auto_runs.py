"""Automatic save backups: the settings on the handheld, and one run through the games that are due.

The settings belong to the handheld, so every computer that manages it shows and changes the same ones. When each game was
last backed up is kept there too, in a file of its own: a change of the settings never gets in the way of a run.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import re
import time
from collections.abc import Callable, Iterable
from typing import Any

from ..jobs import JobCancelledError
from ..locks import OperationLockedError
from ..safety import SafetyViolationError, parse_remote_json_result
from ..transport.base import HandheldTransport
from . import auto_copies
from .auto_backup import (
    DAY,
    EVERY_CHOICES,
    HOUR,
    KEEP_DAYS_CHOICES,
    clock_problem,
    games_due,
    plan_cleanup,
)
from .mods.engines import list_installed_mods
from .save_picker import find_saves
from .saves import _RUNNING_PROCESS_QUERY, _parse_running_processes

DEFAULTS: dict[str, Any] = {
    "games": [], "every": "day", "limit_mb": 0, "may_delete": False, "before_mods": False, "mods_keep_days": 7,
}
MOST_GAMES = 500
_PROBLEMS = (OSError, RuntimeError, ValueError)
_PLAYING = "A game is running. Backups go on after you close it."

_STATE_SNIPPET = r"""
import json, os, secrets, time

FORMAT = 1
_env = os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip()
cfg_dir = os.path.expanduser(_env) if _env else os.path.join(os.environ.get("USERPROFILE") or os.path.expanduser("~"), ".ally-companion")
SETTINGS, DONE = os.path.join(cfg_dir, "auto_backup.json"), os.path.join(cfg_dir, "auto_backup_done.json")

def read(path):
    # Returns what is stored and why it must not be written, if so.
    if not os.path.lexists(path):
        return {}, ""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except ValueError:
        return {}, "damaged"
    if not isinstance(data, dict):
        return {}, "damaged"
    return (data, "") if data.get("format") == FORMAT else ({}, "newer")

def write(path, data):
    os.makedirs(cfg_dir, exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps({**data, "format": FORMAT}, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)

def change(path, how):
    data, problem = read(path)
    if problem == "newer":
        return problem
    if problem:
        os.replace(path, f"{path}.damaged-{secrets.token_hex(4)}")
    how(data)
    write(path, data)
    return ""

def answer(problem=""):
    settings, p1 = read(SETTINGS)
    done, p2 = read(DONE)
    print(json.dumps({"ok": True, "settings": settings, "done": done, "clock": time.time(),
                      "problem": problem or p1 or ("newer" if p2 == "newer" else "")}))
"""

_NEWER = "A newer version of Ally Companion set up the automatic backups on this handheld. Update this one to change them."
_DAMAGED = "The settings for automatic backups are damaged, so they count as turned off. Choose your games again."


def _is_valid(key: str, value: Any) -> bool:
    if key == "games":
        return isinstance(value, list) and len(value) <= MOST_GAMES and all(isinstance(n, str) and 0 < len(n) <= 300 for n in value)
    if key == "every":
        return isinstance(value, str) and value in EVERY_CHOICES
    if key in ("may_delete", "before_mods"):
        return isinstance(value, bool)
    if type(value) is not int:
        return False
    return value in KEEP_DAYS_CHOICES if key == "mods_keep_days" else key == "limit_mb" and 0 <= value <= 100_000_000


def checked(changes: dict[str, Any]) -> dict[str, Any]:
    """Return the changes if every one of them makes sense."""
    for key, value in changes.items():
        if not _is_valid(key, value):
            raise SafetyViolationError(f"This is not a valid choice for automatic backups: {key}")
    return {k: sorted(set(v), key=str.lower) if k == "games" else v for k, v in changes.items()}


def _names(value: Any) -> list[str]:
    return [n for n in value if isinstance(n, str)] if isinstance(value, list) else []


def _seconds(value: Any) -> float:
    return float(value) if isinstance(value, (int, float)) and math.isfinite(value) else 0.0


def _state(raw: dict[str, Any]) -> dict[str, Any]:
    """Fill in what is missing. A stored value that makes no sense counts as not chosen, so nothing is on by accident."""
    settings = dict(DEFAULTS)
    stored = raw.get("settings") or {}
    for key in DEFAULTS:
        if key in stored:
            with contextlib.suppress(SafetyViolationError):
                settings.update(checked({key: stored[key]}))
    done = raw.get("done") or {}
    listed = done.get("games")
    games = {
        name: entry for name, entry in (listed if isinstance(listed, dict) else {}).items()
        if isinstance(entry, dict) and isinstance(entry.get("at"), int)
    }
    return {
        "settings": settings,
        "changed_by": str(stored.get("changed_by") or ""),
        "changed_at": _seconds(stored.get("changed_at")),
        "done": {
            "games": games, "looked": _seconds(done.get("looked")), "seen": _seconds(done.get("seen")),
            "asked": _names(done.get("asked")), "removed": _names(done.get("removed")),
        },
        "problem": {"newer": _NEWER, "damaged": _DAMAGED}.get(str(raw.get("problem") or ""), ""),
        "clock": _seconds(raw.get("clock")),
    }


def _ask(transport: HandheldTransport, code: str) -> dict[str, Any]:
    res = transport.run_python(_STATE_SNIPPET + code, timeout=30)
    raw = parse_remote_json_result(
        res, "The settings for automatic backups could not be read.", require_ok=True,
        if_lost="Look at the settings again before you change them.",
    )
    return _state(raw)


def read_state(transport: HandheldTransport) -> dict[str, Any]:
    return _ask(transport, "answer()\n")


def change_settings(transport: HandheldTransport, changes: dict[str, Any], *, computer: str) -> dict[str, Any]:
    """Change only what is named, and note which computer did it."""
    wanted = json.dumps({**checked(changes), "changed_by": computer[:80]})
    state = _ask(
        transport,
        f"wanted = json.loads({wanted!r})\n"
        'answer(change(SETTINGS, lambda data: data.update(wanted, changed_at=time.time())))\n',
    )
    if state["problem"]:
        raise SafetyViolationError(state["problem"])
    return state


def _note(transport: HandheldTransport, **what: Any) -> None:
    """Write down what a run did: ``game`` with ``at`` and ``mark``, ``removed`` copies, or ``looked`` (seconds ago) for ``asked`` games."""
    _ask(
        transport,
        f"what = json.loads({json.dumps(what)!r})\n"
        "def how(data):\n"
        "    data['seen'] = time.time()\n"
        "    if 'looked' in what:\n"
        "        data.update(looked=time.time() - what['looked'], asked=what['asked'])\n"
        "    if 'removed' in what:\n"
        "        before = data.get('removed') if isinstance(data.get('removed'), list) else []\n"
        "        data['removed'] = [*before, *what['removed']][-2000:]\n"
        "    if 'game' in what:\n"
        "        games = data.get('games') if isinstance(data.get('games'), dict) else {}\n"
        "        data['games'] = {**games, what['game']: {'at': what['at'], 'mark': what['mark']}}\n"
        "answer(change(DONE, how))\n",
    )


def time_to_look(state: dict[str, Any], now: float, *, just_opened: bool = False) -> bool:
    """Say whether any chosen game can be due, without asking the handheld for its saves."""
    settings, done = state["settings"], state["done"]
    if not settings["games"] or state["problem"]:
        return False
    if set(settings["games"]) - set(done["games"]) - set(done["asked"]):
        return True  # chosen since the last look
    if settings["every"] == "open":
        return just_opened
    return not 0 <= now - done["looked"] < EVERY_CHOICES[settings["every"]]


def mark_of(game: dict[str, Any]) -> str:
    """A short code that changes with every change of a game's saves, also when a file gets an older date."""
    if game.get("mark"):
        return str(game["mark"])
    rows = sorted([s["id"], s["files"], s["bytes"], s["modified"]] for s in game["saves"])
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:24]


def _is_playing(transport: HandheldTransport) -> bool:
    found = transport.run_powershell(_RUNNING_PROCESS_QUERY, timeout=15)
    if not found.ok:
        raise SafetyViolationError("It could not be checked whether a game is running, so no backup was made.")
    return bool(_parse_running_processes(found.stdout)[1])


def _answers(transport: HandheldTransport) -> bool:
    try:
        read_state(transport)
    except _PROBLEMS:
        return False
    return True


def run_due(
    transport: HandheldTransport,
    *,
    all_saves: dict[str, Any] | None,
    just_opened: bool = False,
    only: Iterable[str] = (),
    preferred_data_root: str = "",
    custom_emulation_root: str | None = None,
    mods_of: Callable[[str], list[dict[str, Any]] | None] = lambda _game: None,
    lock: Callable[[], contextlib.AbstractContextManager[Any]] = contextlib.nullcontext,
    tell: Callable[[list[dict[str, Any]]], None] = lambda _queue: None,
    skipped: Callable[[str], bool] = lambda _game: False,
    check: Callable[[], None] = lambda: None,
) -> dict[str, Any]:
    """Back up every chosen game that is due, one after the other, then look at old copies.

    ``all_saves`` is the last full list of saves. Without it nothing is removed. ``only`` backs up these games now, whether due or not.
    ``lock`` is held for one game at a time, so other work can go in between. ``again`` in the answer says that something
    was put off or failed, and is worth another try before the regular time.
    """
    state = read_state(transport)
    if state["problem"]:
        raise SafetyViolationError(state["problem"])
    settings, done = state["settings"], state["done"]
    ahead = state["clock"] - time.time()  # the dates of the saves come from the handheld, so its clock counts
    chosen = list(only) or settings["games"]
    if not chosen:
        return {"ok": True, "queue": [], "cleanup": None}
    queue: dict[str, dict[str, Any]] = {g: {"game": g, "state": "waiting", "why": ""} for g in chosen}

    def say(game: str, state_: str, why: str = "") -> None:
        queue[game].update(state=state_, why=why)
        tell([dict(q) for q in queue.values()])

    tell([dict(q) for q in queue.values()])
    if _is_playing(transport):
        for game in chosen:
            say(game, "later", _PLAYING)
        return {"ok": True, "playing": True, "again": True, "queue": list(queue.values()), "cleanup": None}

    scan = find_saves(
        transport, preferred_data_root=preferred_data_root, custom_emulation_root=custom_emulation_root, only=chosen
    )
    # What is due comes from the backups that are really there. A note about one that was deleted would be wrong.
    copies = auto_copies.list_copies(transport, preferred_data_root=preferred_data_root)["copies"]
    marks = {game["name"]: mark_of(game) for game in scan["games"]}
    whole_ones = {(c["game"], c["mark"]) for c in copies if c["complete"]}
    not_whole = {(c["game"], c["mark"]) for c in copies if not c["complete"]}
    last: dict[str, int] = {}
    for made in copies if not only else ():
        if made["complete"] and (made["reason"] == "schedule" or (made["game"], marks.get(made["game"])) in whole_ones):
            last[made["game"]] = max(made["at"], last.get(made["game"], 0))
    saves = [
        {"name": name, "modified": 0 if (name, mark) in whole_ones else state["clock"] + 1} for name, mark in marks.items()
    ]
    due, waiting = games_due(saves, chosen, last, every=settings["every"], now=state["clock"], just_opened=just_opened)
    for game, why in waiting.items():
        if game in scan.get("unknown", ()):
            why = "The program that finds the saves does not know this name any more. Choose the game again."
        found_none = game not in marks
        say(game, "missing" if found_none else "nothing" if why.startswith("Nothing") else "later", why)

    playing = lost = again = False
    for item in due:
        check()
        if skipped(item.game):
            say(item.game, "skipped", "You skipped it this time.")
            continue
        if playing or lost:
            say(item.game, "later", _PLAYING if playing else "The handheld did not answer, so this one waits for the next time.")
            continue
        say(item.game, "running")
        tried_before = False
        try:
            with lock():
                playing = _is_playing(transport)  # the search takes a while, and a game may have been started since
                if playing:
                    say(item.game, "later", _PLAYING)
                    continue
                if not only:
                    now = read_state(transport)
                    if item.game not in now["settings"]["games"]:
                        say(item.game, "nothing", "It is not chosen any more.")
                        continue
                    theirs = now["done"]["games"].get(item.game)
                    if theirs and theirs != done["games"].get(item.game) and theirs.get("mark") == marks[item.game]:
                        say(item.game, "nothing", "Another computer has just backed it up.")
                        continue
                tried_before = (item.game, marks[item.game]) in not_whole
                made = auto_copies.make_copy(
                    transport, scan, item.game, mods=mods_of(item.game), mark=marks[item.game], whole_only=tried_before,
                    preferred_data_root=preferred_data_root, now=time.time() + ahead,
                )
                whole = made["complete"]
                if whole:
                    _note(transport, game=item.game, at=made["at"], mark=marks[item.game])
        except JobCancelledError:
            raise
        except auto_copies.CannotCopyError as exc:
            say(item.game, "failed", str(exc))
            continue
        except OperationLockedError as exc:
            again = True
            say(item.game, "later", str(exc))
            continue
        except _PROBLEMS as exc:
            # A game that cannot be copied must not keep the others waiting. Only a handheld that is gone does that.
            lost = not _answers(transport)
            # A file that is always in use is tried again at the regular time, not every hour.
            again = again or lost or not tried_before
            say(item.game, "failed", str(exc))
            continue
        again = again or not whole
        parts = ["Its settings in the Windows registry are not part of it. Use Back Up for those."] if made["registry_left_out"] else []
        if made["links_left_out"]:
            names = sorted({path.rsplit("/", 1)[-1] for path in made["links_left_out"]})
            shown = f"{', '.join(names[:4])}{' and more' if len(names) > 4 else ''}"
            parts.append(f"Not part of it, because they are links to other folders: {shown}. Those saves need a backup of their own.")
        say(item.game, "done" if whole else "failed", " ".join(parts) if whole else "Some files were in use, so it is tried again soon.")

    out: dict[str, Any] = {"cleanup": None, "again": again or playing or lost, "playing": playing}
    if not only and not lost:
        if all_saves and not playing and (not again or any(q["state"] == "done" for q in queue.values())):
            try:
                with lock():
                    # The settings may have changed during the run. When it was last used is as it was before the run.
                    now = {**read_state(transport), "done": done}
                    out["cleanup"] = clean_up(transport, now, [all_saves, scan], preferred_data_root=preferred_data_root)
                    if out["cleanup"]["removed"]:
                        _note(transport, removed=out["cleanup"]["removed"])
            except OperationLockedError:
                pass  # next time
            except _PROBLEMS as exc:
                out["cleanup_problem"] = str(exc)  # the backups themselves are fine
        early = max(0, EVERY_CHOICES[settings["every"]] - HOUR) if out["again"] else 0
        _note(transport, looked=early, asked=chosen)
    return {"ok": not any(q["state"] == "failed" for q in queue.values()), "queue": list(queue.values()), **out}


def clean_up(
    transport: HandheldTransport,
    state: dict[str, Any],
    scans: list[dict[str, Any]],
    *,
    preferred_data_root: str = "",
    preview: bool = False,
) -> dict[str, Any]:
    """Look at the old copies. They are removed only when that was turned on, and never in a preview."""
    settings = state["settings"]
    found = auto_copies.list_copies(transport, preferred_data_root=preferred_data_root)
    plan = plan_cleanup(
        found["copies"],
        limit_bytes=settings["limit_mb"] * 1_000_000,
        may_delete=settings["may_delete"] and not preview,
        now=found["clock"],
        clock_trouble=clock_problem(found["clock"], time.time(), state["done"]["seen"]),
    )
    out = {**plan, "copies": found["copies"], "left_alone": found["left_alone"], "removed": []}
    if plan["delete"]:
        never = sorted({folder for scan in scans for folder in auto_copies.save_folders(scan)})
        gone = auto_copies.remove_copies(transport, plan["delete"], never=never, preferred_data_root=preferred_data_root)
        out["removed"] = gone["removed"]
        out["left_alone"] = [*found["left_alone"], *gone["left_alone"]]
    return out


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.casefold())


def mods_in(transport: HandheldTransport, install_dir: str, adapter: str) -> list[dict[str, Any]] | None:
    """The mods of a game, or None when that cannot be said. A backup never fails because of it."""
    try:
        found = list_installed_mods(transport, install_dir, adapter)["mods"]
    except (*_PROBLEMS, KeyError):
        return None
    return [
        {"name": str(m["name"])[:200], "version": str(m.get("version") or "")[:60], "on": m.get("enabled") is not False}
        for m in found[:1000]
    ]


def before_mods(
    transport: HandheldTransport,
    game: str,
    *,
    mods: Callable[[], list[dict[str, Any]] | None] = lambda: None,
    known_names: Iterable[str] = (),
    preferred_data_root: str = "",
    custom_emulation_root: str | None = None,
    lock: Callable[[], contextlib.AbstractContextManager[Any]] = contextlib.nullcontext,
) -> dict[str, Any] | None:
    """Back up a game's saves before its mods change, if that is turned on. Call it before every such change.

    The handheld is asked each time, because another computer may have turned it on. Raises when the backup did not work,
    so that no change goes on silently.
    """
    state = read_state(transport)
    if state["problem"]:
        raise SafetyViolationError(state["problem"])
    if not state["settings"]["before_mods"]:
        return None
    if not game:
        raise SafetyViolationError("It is not known which game this belongs to, so its saves were not backed up.")
    if _is_playing(transport):
        raise SafetyViolationError("A game is running, so its saves could not be backed up first. Close it before you change mods.")
    active = mods()
    with lock():
        return back_up_before_mods(
            transport, game, keep_days=state["settings"]["mods_keep_days"], mods=active, known_names=known_names,
            preferred_data_root=preferred_data_root, custom_emulation_root=custom_emulation_root,
        )


def back_up_before_mods(
    transport: HandheldTransport,
    game: str,
    *,
    keep_days: int,
    mods: list[dict[str, Any]] | None,
    known_names: Iterable[str] = (),
    preferred_data_root: str = "",
    custom_emulation_root: str | None = None,
) -> dict[str, Any] | None:
    """Make that backup, or use one from the last hour if no save has changed since. None if there are no saves yet."""
    # A store writes a name a little differently from the list of saves, for example with a trademark sign.
    ask = sorted({n for n in known_names if _plain(n) == _plain(game)}) or [game]
    scan = find_saves(
        transport, preferred_data_root=preferred_data_root, custom_emulation_root=custom_emulation_root, only=ask
    )
    listed = [g for g in scan["games"] if _plain(g["name"]) == _plain(game)]
    if not listed and scan["engine"] == "ludusavi" and not scan.get("unknown"):
        return None  # Ludusavi knows the game and found no save, so there is nothing that could get lost
    names = [g["name"] for g in listed if g["saves"]]
    if len(names) != 1:
        raise SafetyViolationError(f"No saves were found for {game}, so nothing was backed up.")
    [found] = [g for g in scan["games"] if g["name"] == names[0]]
    mark = mark_of(found)
    listing = auto_copies.list_copies(transport, preferred_data_root=preferred_data_root)
    for copy in listing["copies"]:
        # Turning five mods on and off in a row needs one backup, not five. But it has to stay as long as a new one would.
        long_enough = copy["forever"] or (keep_days and (copy["keep_until"] or 0) >= listing["clock"] + keep_days * DAY - HOUR)
        if long_enough and (copy["game"], copy["reason"], copy["mark"], copy["complete"]) == (names[0], "mods", mark, True):
            return {**copy, "same_as_before": True}
    made = auto_copies.make_copy(
        transport, scan, names[0], reason="mods", mark=mark, keep_days=keep_days, mods=mods,
        preferred_data_root=preferred_data_root, now=listing["clock"],
    )
    if not made["complete"]:
        raise SafetyViolationError(f"Some saves of {game} are in use, so the backup is not complete. Close the game first.")
    return made


def changed_mods(then: Any, now: list[dict[str, Any]] | None) -> dict[str, list[str]] | None:
    """Compare the mods that were on when a backup was made with those that are on now. None if that is not known."""
    if not isinstance(then, list) or now is None:
        return None

    def active(mods: list[Any]) -> dict[str, str]:
        return {str(m.get("name")): str(m.get("version") or "") for m in mods if isinstance(m, dict) and m.get("on")}

    before, today = active(then), active(now)
    return {
        "missing": sorted(set(before) - set(today)),
        "added": sorted(set(today) - set(before)),
        "other_version": sorted(n for n in set(before) & set(today) if before[n] and today[n] and before[n] != today[n]),
    }


__all__ = [
    "DEFAULTS",
    "back_up_before_mods",
    "before_mods",
    "change_settings",
    "changed_mods",
    "checked",
    "clean_up",
    "mark_of",
    "mods_in",
    "read_state",
    "run_due",
    "time_to_look",
]
