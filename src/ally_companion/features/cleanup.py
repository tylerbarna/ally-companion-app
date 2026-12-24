"""When and how long each installed game was played and where its saves are, to decide which ones to remove. Reads only."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Iterable
from datetime import datetime
from typing import Any

from ..safety import parse_remote_json_result
from ..transport.base import HandheldTransport
from .game_info import _same as clean_name

STORES = ("steam", "xbox", "gog", "epic", "other")
# Steam started in 2003. It writes 0 or a day in 1970 for games it knows no date of.
_FIRST_REAL_DATE = 1_041_379_200
_LONGEST_PLAY = 100 * 366 * 86400
_FRESH_SCAN = 86400
_JUST_NOW = 15 * 60  # the helper notes that it is watching every five minutes

# Runs on the handheld, so that only the two numbers of each game leave it. The file also holds friends and chats.
STEAM_TIMES_SNIPPET = r'''
import json, os, re
_VDF_TOKEN = re.compile(r'"((?:\\.|[^"\\\r\n])*)"|([{}])|//[^\r\n]*|("[^\r\n]*)|([^\s{}"]+)')

def read_vdf(text):
    """Return the tree with lower case keys, and whether all of the text made sense."""
    root = {}
    stack, key, whole = [root], None, True
    for match in _VDF_TOKEN.finditer(text.lstrip("\ufeff")):
        word, brace, torn, bare = match.groups()
        if brace == "{":
            # A block without a name is read but belongs to nobody, so its numbers cannot land at another game.
            child = stack[-1].get(key) if key is not None else {}
            whole = whole and key is not None
            if not isinstance(child, dict):
                child = {}
                stack[-1][key] = child
            stack.append(child)
            key = None
        elif brace:
            whole = whole and key is None and len(stack) > 1
            key = None
            if len(stack) > 1:
                stack.pop()
        elif torn is not None:
            key, whole = None, False
        elif word is not None or (bare and not bare.startswith("[")):
            value = bare if word is None else re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m[1], m[1]), word)
            if key is None:
                key = value.lower()
            else:
                stack[-1].setdefault(key, value)
                key = None
    return root, whole and key is None and len(stack) == 1

def _read_vdf_file(path, limit):
    # A longer file is cut off, which read_vdf reports like any other damage.
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        return read_vdf(fh.read(limit))

def steam_times(steam_path, app_ids, manifests, limit=64 * 1024 * 1024):
    out = {"ok": True, "accounts": [], "manifests": {}, "unreadable": 0}
    users = os.path.join(steam_path, "userdata")
    try:
        names = sorted(n for n in os.listdir(users) if n.isdecimal() and int(n))
    except OSError:
        names = []
    for name in names:
        path = os.path.join(users, name, "config", "localconfig.vdf")
        if not os.path.isfile(path):
            continue
        try:
            node, whole = _read_vdf_file(path, limit)
        except OSError:
            node, whole = {}, False
        for part in ("userlocalconfigstore", "software", "valve", "steam", "apps"):
            if part == "software" and not node:
                whole = False
            node = node.get(part)
            if not isinstance(node, dict):
                node = {}
        out["unreadable"] += not whole
        found = {a: node[a] for a in app_ids if isinstance(node.get(a), dict)}
        out["accounts"].append({a: [f.get("lastplayed"), f.get("playtime")] for a, f in found.items()})
    for app_id, path in manifests.items():
        try:
            state = _read_vdf_file(path, 4 * 1024 * 1024)[0].get("appstate")
        except OSError:
            continue
        if isinstance(state, dict) and state.get("appid") == app_id:
            out["manifests"][app_id] = state.get("lastplayed")
    return out
'''


def read_steam_times(
    transport: HandheldTransport, *, steam_path: str, games: Iterable[dict[str, Any]], timeout: int = 60
) -> dict[str, Any]:
    """Read when and how long each installed Steam game was played. The answer goes into ``game_facts``."""
    steam = [g for g in games if str(g.get("store") or "").startswith("steam")]
    if not steam_path or not steam:
        return {"accounts": [], "manifests": {}, "unreadable": 0}
    ids = json.dumps(sorted({str(g["id"]) for g in steam}))
    manifests = json.dumps({str(g["id"]): g["acf_path"] for g in steam if g.get("acf_path")})
    code = f"{STEAM_TIMES_SNIPPET}\nprint(json.dumps(steam_times({json.dumps(steam_path)}, {ids}, {manifests})))\n"
    return parse_remote_json_result(
        transport.run_python(code, timeout=timeout),
        "The times from Steam could not be read. Choose Refresh to try again.",
        require_ok=True,
    )


def _number(value: Any) -> float | None:
    """A number that is not negative, or None. Steam writes its numbers as text."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        number = float(value)
    except (OverflowError, ValueError):
        return None
    return number if math.isfinite(number) and number >= 0 else None


def _moment(value: Any, now: float) -> int | None:
    """Seconds since 1970, from a number or an ISO text with a time zone. None for a day that cannot be true."""
    number = _number(value)
    if number is None and isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
            number = parsed.timestamp() if parsed.tzinfo else None
        except (OverflowError, ValueError):
            number = None
    return int(number) if number is not None and _FIRST_REAL_DATE <= number <= now + 86400 else None


def _duration(value: Any, unit: int = 1) -> int | None:
    number = _number(value)
    return int(number * unit) if number is not None and number * unit <= _LONGEST_PLAY else None


def _store(raw: Any) -> str:
    store = str(raw or "").lower().replace("steam_archived", "steam")
    return store if store in STORES else "other"


def _steam_facts(steam: dict[str, Any], app_id: str, now: float) -> dict[str, Any]:
    rows = [a[app_id] for a in steam.get("accounts") or [] if app_id in a]
    days = [_moment(v, now) for v in [*(r[0] for r in rows), (steam.get("manifests") or {}).get(app_id)]]
    times = [_duration(r[1], 60) for r in rows]
    return {
        "last_played": max((d for d in days if d), default=None),
        "play_seconds": sum(t for t in times if t is not None) if any(t is not None for t in times) else None,
    }


def _local_day(text: Any) -> float | None:
    """Playnite writes the last day in the time of the PC it ran on, without saying which."""
    try:
        return datetime.fromisoformat(str(text)).timestamp()
    except (OSError, OverflowError, ValueError):
        return None


def _tracked(games: list[dict[str, Any]], sessions: Iterable[dict[str, Any]], now: float, *, add_up: bool = True) -> list[dict[str, Any]]:
    """Add up the recorded sessions of each game. A session that could belong to two games counts for neither."""
    by_id = {(_store(g.get("store")), str(g.get("id"))): i for i, g in enumerate(games)}
    by_name: dict[str, list[int]] = {}
    for i, game in enumerate(games):
        by_name.setdefault(clean_name(str(game.get("name") or "")), []).append(i)
    out: list[dict[str, Any]] = [{"last_played": None, "play_seconds": None, "last_from": "", "seconds_from": ""} for _ in games]
    for session in sessions:
        seconds = _duration(session.get("seconds"))
        store = _store(session["store"]) if session.get("store") else ""
        store_id = str(session.get("store_id") or "")
        at = by_id.get((store, store_id)) if store_id else None
        if at is None:
            same = [
                i for i in by_name.get(clean_name(str(session.get("game") or "")) or "\0", [])
                if store in ("", _store(games[i].get("store")))
            ]
            # Xbox games are listed by folder name here, so only there a different id says nothing.
            at = same[0] if len(same) == 1 and (not store_id or store not in ("steam", "gog", "epic")) else None
        if at is None or not seconds:
            continue
        facts = out[at]
        before = facts["play_seconds"] or 0
        facts["play_seconds"] = before + seconds if add_up else max(before, seconds)
        source = "playnite" if session.get("source") == "playnite" else "tracker"
        facts["seconds_from"] = source if facts["seconds_from"] in ("", source) else "both"
        end = _moment(session.get("end"), now) or _moment(session.get("start"), now)
        if end and end > (facts["last_played"] or 0):
            facts["last_played"], facts["last_from"] = end, source
    return out


def _best(steam: int | None, tracked: int | None, imported: int | None) -> tuple[int | None, str]:
    """The largest of them and where it is from. All may have counted the same evening, so they are never added."""
    known = {"steam": steam, "tracker": tracked, "playnite": imported}
    return max(((value, name) for name, value in known.items() if value is not None), key=lambda v: v[0], default=(None, ""))


def _name_index(known: dict[str, Any]) -> Callable[[str], Any]:
    """Look games up by name, then by the name without signs and accents if only one game fits."""
    cleaned: dict[str, list[Any]] = {}
    for name, value in known.items():
        cleaned.setdefault(clean_name(name), []).append(value)

    def find(name: str) -> Any:
        same = cleaned.get(clean_name(name) or "\0", [])
        return known.get(name) or (same[0] if len(same) == 1 else None)

    return find


def _watched_since(moment: int | None, tracked: Iterable[Iterable[float]], now: float) -> bool:
    """Whether play time was counted without a gap from this moment until now. Only then nothing was missed after it."""
    return moment is not None and any(start <= moment and end >= now - _JUST_NOW for start, end in tracked)


def _save_state(
    entry: dict[str, Any] | None, backup: dict[str, Any] | None, last_played: int | None, scanned_at: int, now: float,
    *, backups_known: bool, sure: bool,
) -> tuple[str, str]:
    """Say whether the newest saves are also kept somewhere else, and why: "cloud", "backed_up", "neither" or "unknown".

    An older copy does not count as one. ``sure`` is whether nobody can have played after ``last_played``. If that is not
    known, only a look at the saves from today can call them safe.
    """
    state, why = _seen_state(entry, backup, last_played, scanned_at, now, backups_known=backups_known)
    if state in ("cloud", "backed_up") and not sure and now - scanned_at > _FRESH_SCAN:
        return "unknown", "It is not known when you last played. Look for your saves on the Saves page, then the app can tell."
    return state, why


def _seen_state(
    entry: dict[str, Any] | None, backup: dict[str, Any] | None, last_played: int | None, scanned_at: int, now: float,
    *, backups_known: bool,
) -> tuple[str, str]:
    backed_up_at = _moment((backup or {}).get("at"), now)
    played_since = bool(entry and last_played and last_played > scanned_at)
    if played_since:
        entry = None
    newest = _moment((entry or {}).get("modified"), now) or last_played
    backup_is_new = bool(backed_up_at and not backup["single_saves"] and backed_up_at >= (newest or 0))
    cloud = (entry or {}).get("cloud") or {}
    part_online = "Only its settings are online." if (entry or {}).get("settings_only") else (
        "Some of its saves are in the Windows registry, and those are not online." if (entry or {}).get("registry") else "")
    if cloud.get("state") in ("steam", "xbox"):
        if not part_online:
            return "cloud", str(cloud.get("detail") or "")
        cloud = {"detail": part_online}
    if backup_is_new:
        return "backed_up", "Your backup has the newest saves." if newest else "There is a backup of this game's saves."
    if not backups_known:
        return "unknown", "Your backups could not be read."
    if backed_up_at and backup["single_saves"]:
        why = "Only some of this game's saves are in your backup."
    elif backed_up_at:
        why = "Your backup is older than the newest saves." if entry else "You have played since the last backup."
    elif entry:
        why = str(cloud.get("detail") or "")
    elif played_since:
        why = "You have played since the saves were last checked."
    elif scanned_at:
        why = "No saves were found for this game."
    else:
        why = "The saves have not been checked yet."
    # Without a look at the saves themselves nobody can say that they are kept nowhere.
    return ("neither" if entry else "unknown"), why


def game_facts(
    games: Iterable[dict[str, Any]],
    *,
    steam: dict[str, Any] | None = None,
    scan: dict[str, Any] | None = None,
    backups: dict[str, Any] | None = None,
    sessions: Iterable[dict[str, Any]] = (),
    totals: Iterable[dict[str, Any]] = (),
    tracked: Iterable[Iterable[float]] = (),
    now: float | None = None,
) -> dict[str, Any]:
    """Join everything known about each installed game. What is not known is None, or "unknown" for the saves.

    ``games`` are those of the overview, ``steam`` comes from ``read_steam_times``, ``scan`` from the Saves page
    (``load_scan``), ``backups`` is ``last_backups`` from ``list_save_snapshots``, or None if they could not be read.
    ``totals`` are those of an import: ``seconds`` a game was played in all, and ``last_activity``.
    ``tracked`` are the times in which Playtime was counting. Without them, the end of a session does not say when the game
    was last played, because it may have been played later without being counted.
    """
    now = time.time() if now is None else now
    installed, steam = list(games), steam or {}
    find_saves = _name_index({g["name"]: g for g in (scan or {}).get("games") or []})
    find_backup = _name_index(backups or {})
    scanned_at = int((scan or {}).get("scanned_at") or 0)
    rows, tracked = {}, [list(period) for period in tracked]
    imported = _tracked(installed, ({**t, "end": _local_day(t.get("last_activity"))} for t in totals), now, add_up=False)
    for game, counted, total in zip(installed, _tracked(installed, sessions, now), imported, strict=True):
        name, store_id = str(game.get("name") or ""), str(game.get("id") or "")
        facts = _steam_facts(steam, store_id, now) if _store(game.get("store")) == "steam" else {}
        seconds, seconds_from = _best(facts.get("play_seconds"), counted["play_seconds"], total["play_seconds"])
        last, last_from = _best(facts.get("last_played"), counted["last_played"], total["last_played"])
        seconds_from = counted["seconds_from"] if seconds_from == "tracker" else seconds_from
        last_from = counted["last_from"] if last_from == "tracker" else last_from
        # Steam knows the day of its own games. If one was played much later than Steam knows, nobody knows the last day.
        steam_day = facts.get("last_played")
        sure = _watched_since(last, tracked, now) or bool(steam_day and last and last - steam_day < 86400)
        saves = find_saves(name)
        state, detail = _save_state(saves, find_backup(name), last, scanned_at, now, backups_known=backups is not None, sure=sure)
        rows[f"{game.get('store')}:{store_id}:{game.get('drive') or ''}"] = {
            "last_played": last if sure else None,
            "last_played_from": last_from if sure else "",
            "play_seconds": seconds,
            "play_seconds_from": seconds_from,
            "save_state": state,
            "save_detail": detail,
            "save_name": saves["name"] if saves else "",
        }
    notes = []
    accounts = len(steam.get("accounts") or [])
    if accounts > 1:
        notes.append(
            f"{accounts} Steam accounts are used on this handheld. Time played is added up over all of them, "
            "and last played is the latest of them."
        )
    if steam.get("unreadable"):
        notes.append("Some of Steam's own records are damaged, so times can be missing or too low.")
    return {"games": rows, "notes": notes}


__all__ = ["game_facts", "read_steam_times"]
