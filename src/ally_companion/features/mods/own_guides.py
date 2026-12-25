"""Guides that did not come with the app: those somebody made on this computer, and approved ones fetched from GitHub.

Both are in ``mod-guides.json`` beside the settings. Nothing is ever sent from here: sharing opens GitHub's own page for a
new file with the guide filled in, and the person sends it there with their own account.

Fetching is off unless somebody turns it on or presses the button. It takes the guides that are in the public repository,
where somebody accepts each one, and checks them again here. A guide can only suggest folders and show steps.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

from ... import __version__, updates
from ...safety import SafetyViolationError, write_json_atomic
from .common import plain_name
from .guide_files import (
    FOLDER,
    MAX_BYTES,
    GuideError,
    as_text,
    check,
    guide_file,
    known_number,
    read,
)

FETCH_EVERY_SECONDS = 24 * 3600
_MOST_FILES = 1000  # GitHub does not list more
_MOST_AT_ONCE = 300
_MOST_FAILED = 3  # downloads in a row. Then the connection is gone, or GitHub wants a pause
_MOST_OWN = 500
_FILE_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,100}\.json", re.ASCII)
_LONGEST_ADDRESS = 7000  # GitHub refuses longer ones

_lock = threading.RLock()
_seen: tuple[Any, dict[str, Any]] | None = None


def _path() -> Path:
    from ...config import config_dir

    return config_dir() / "mod-guides.json"


def _stamp(path: Path) -> Any:
    try:
        info = path.stat()
    except OSError:
        return (str(path), None)
    return (str(path), info.st_mtime_ns, info.st_size)


def _load() -> dict[str, Any]:
    """Return what is stored, checked. It is read again only when the file has changed."""
    global _seen
    path = _path()
    with _lock:
        stamp = _stamp(path)
        if _seen and _seen[0] == stamp:
            return _seen[1]
        raw, state = _read(path)
        found: dict[str, Any] = {"own": {}, "fetched": {}, "sha": {}, "checked_at": 0, "unread": {}, "state": state}
        if raw.get("app") == __version__:  # a newer app brings the approved guides itself
            found["checked_at"] = raw["checked_at"] if isinstance(raw.get("checked_at"), (int, float)) else 0
        for kind in ("own", "fetched"):
            if kind == "fetched" and raw.get("app") != __version__:
                continue
            for name, data in (raw.get(kind) if isinstance(raw.get(kind), dict) else {}).items():
                try:
                    found[kind][str(name)] = check(data)
                except GuideError:
                    if kind == "own":
                        try:
                            json.dumps(data)
                        except RecursionError:
                            found["state"] = "damaged"  # it can't be written again, so the file itself is kept
                        else:
                            found["unread"][str(name)] = data  # perhaps from a newer version: kept, not used
        shas = raw.get("sha") if isinstance(raw.get("sha"), dict) else {}
        found["sha"] = {n: s for n, s in shas.items() if n in found["fetched"] and isinstance(s, str)}
        _seen = (stamp, found) if state != "busy" else None
        return found


def _read(path: Path) -> tuple[dict[str, Any], str]:
    """Return what is in the file, and whether it was fine, damaged, or could not be opened just now."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, "fine"
    except OSError:
        return {}, "busy"
    except (ValueError, RecursionError):
        return {}, "damaged"
    return (data, "fine") if isinstance(data, dict) else ({}, "damaged")


def _save(data: dict[str, Any]) -> None:
    global _seen
    if data["state"] == "busy":  # writing now would lose what is in it
        raise SafetyViolationError("Your guides can't be opened right now, so nothing was saved. Try again in a moment.")
    if data["state"] == "damaged":
        with contextlib.suppress(OSError):
            _path().replace(_path().with_name("mod-guides-damaged.json"))
    write_json_atomic(_path(), {
        "app": __version__, "checked_at": data["checked_at"], "sha": data["sha"], "fetched": data["fetched"],
        "own": {**data["unread"], **data["own"]},
    })
    _seen = None


def _copy() -> dict[str, Any]:
    return {k: dict(v) if isinstance(v, dict) else v for k, v in _load().items()}


def guides() -> list[tuple[str, dict[str, Any]]]:
    """Return every guide as ``("own" or "fetched", guide)``. The later ones win: those without a number, for copies from other stores."""
    data = _load()
    return [(kind, g) for kind in ("fetched", "own") for g in sorted(data[kind].values(), key=lambda g: not g["steam"])]


def state() -> Any:
    """Return something that changes whenever the stored guides do."""
    return _stamp(_path()), _load()["state"]


def _is_for(guide: dict[str, Any], game: str, steam: Collection[str]) -> bool:
    """Whether a guide is for this game. A remake can have the same name, so the Steam numbers decide if both have one."""
    numbers = guide.get("steam") or []
    return bool(set(numbers) & set(steam)) if numbers and steam else plain_name(guide["name"]) == plain_name(game) != ""


def own(game: str, steam: str = "") -> dict[str, Any] | None:
    """Return the person's own guide for a game: the same one that ``game_rules.rules_for`` uses."""
    fitting = [g for kind, g in guides() if kind == "own" and _is_for(g, game, [steam] if steam else [])]
    return next((g for g in fitting if steam in g["steam"]), fitting[-1] if fitting else None)


def save(data: Any) -> dict[str, Any]:
    """Keep a guide that somebody made on this computer."""
    guide = check(data)
    with _lock:
        stored = _copy()
        stored["own"] = {n: g for n, g in stored["own"].items() if bool(g["steam"]) != bool(guide["steam"]) or not _is_for(g, guide["name"], guide["steam"])}
        if len(stored["own"]) >= _MOST_OWN:
            raise SafetyViolationError(f"There are already {_MOST_OWN} guides of your own. Remove one first.")
        stored["own"][guide_file(guide)] = guide
        stored["unread"].pop(guide_file(guide), None)
        _save(stored)
    return guide


def remove(game: str, steam: str = "") -> bool:
    with _lock:
        shown = own(game, steam)
        if shown:
            stored = _copy()
            stored["own"] = {n: g for n, g in stored["own"].items() if g is not shown}
            _save(stored)
    return bool(shown)


def _public(guide: dict[str, Any]) -> dict[str, Any] | None:
    """Return the guide for this game that is already public, or nothing."""
    from .community_games import COMMUNITY_GUIDES

    for known in (*_load()["fetched"].values(), *COMMUNITY_GUIDES):
        if _is_for(known, guide["name"], guide["steam"]):
            return known
    return None


def _in_words(field: str, value: Any) -> str:
    """Return one part of a guide for people to read. As code, so that nothing in it becomes a link or calls somebody."""
    if field == "places":
        parts = [f"{p['folder'] or 'main folder'}{', a folder for each mod' if p['own_folder'] else ''}{': ' + p['what'] if p['what'] else ''}" for p in value]
    elif field == "loader":
        parts = [f"{value['name']} {value['url']}, {'every mod needs it' if value['needed'] == 'all' else 'some mods need it'}"] if value else []
    elif field == "tool":
        parts = [f"{value['name']} {value['url']}".strip()] if value["name"] else []
    elif isinstance(value, bool):
        parts = ["yes" if value else "no"]
    else:
        parts = [value] if isinstance(value, str) and value else list(value)
    return " / ".join(f"`{p.replace('`', chr(39))}`" for p in parts) or "nothing"


_FIELDS = {
    "places": "Folders", "outside": "Folder outside the game", "loader": "Loader", "tool": "Mod tool", "steps": "Steps", "online": "Warning about playing online",
    "copying_works": "Files are just copied", "workshop": "Steam Workshop",
}


def _what_changed(guide: dict[str, Any], rules: dict[str, Any], file: str) -> str:
    """Return the text for a correction, with the same questions as ``guide_correction.md`` on GitHub."""
    try:
        old = check({"format": 1, "name": guide["name"], **_as_form(rules)})
    except GuideError:
        return ""
    changes = []
    for k, title in _FIELDS.items():
        was, now = old[k], guide[k]
        if isinstance(was, list):  # only the folders and steps that differ
            was, now = [x for x in was if x not in guide[k]], [x for x in now if x not in old[k]]
        if was != now:
            changes.append(f"- {title}: {_in_words(k, was)} is now {_in_words(k, now)}")
    if not changes:
        return ""
    number = f" (Steam {', '.join(guide['steam'])})" if guide["steam"] else ""
    return "\n\n".join((
        f"**Which guide?** `{guide['name'].replace('`', chr(39))}`{number}, in `{file}`",
        "**What was wrong, and what is right?**\n\n" + "\n".join(changes),
        "**Which page says so?**\n\n" + "\n".join(f"- {u}" for u in guide["sources"]),
        "**Did you try it?** " + ("Yes, I added a mod this way, and it worked in the game." if guide["tried"] else "Not yet."),
        "**Which version of the game?** For example Steam, Xbox app or GOG:",
    )) + "\n"


def share(data: Any, rules: dict[str, Any] | None = None) -> dict[str, str]:
    """Return GitHub's page with this guide filled in, and the text that will be public there.

    ``rules`` is what the app says about the game without the person's own guide. If there is something, this is a correction.
    """
    guide = check(data)
    public = _public(guide)
    if public:  # one game, one file
        numbers = public.get("steam", [])
        guide["name"], guide["steam"] = public["name"], list(dict.fromkeys([*numbers, *guide["steam"]]))[:4] if numbers else []
    elif not guide["steam"] and (number := known_number(guide["name"])):
        guide["steam"] = [number]
    guide = check(guide, to_share=True)
    text, file = as_text(guide), f"{FOLDER}/{guide_file(guide)}"
    changes = _what_changed(guide, rules, file) if rules and rules["source"] != "steam" else ""
    # GitHub refuses a new file with a name that is taken.
    page = f"https://github.com/{updates.REPO}/" + (f"edit/main/{file}" if public else "new/main")
    query = {} if public else {"filename": file}
    message = f"{'Correct the mod guide' if changes else 'Mod guide'} for {guide['name']}"
    url = f"{page}?{urllib.parse.urlencode({**query, 'value': text, 'message': message}, quote_via=urllib.parse.quote)}"
    if len(url) > _LONGEST_ADDRESS:  # then the person pastes the text
        url = f"{page}?{urllib.parse.urlencode(query, quote_via=urllib.parse.quote)}".rstrip("?")
    return {"url": url, "text": text, "file": file, "changes": changes}


# --- Fetching approved guides ------------------------------------------------------------------------------------


def _git_sha(raw: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(raw) + raw, usedforsecurity=False).hexdigest()


def _get_file(name: str, *, timeout: float) -> bytes:
    base = updates._test_server() or "https://raw.githubusercontent.com"
    try:
        with updates._open(f"{base}/{updates.REPO}/main/{FOLDER}/{name}", timeout=timeout) as resp:
            return bytes(resp.read(MAX_BYTES + 1))
    except updates._NETWORK_ERRORS as exc:
        raise updates._network_problem(exc) from exc


def fetch_is_due(now: float | None = None) -> bool:
    now = time.time() if now is None else now
    last = _load()["checked_at"]
    return not 0 <= now - last < FETCH_EVERY_SECONDS


def fetch(*, get: Callable[..., bytes] = _get_file, timeout: float = 15) -> dict[str, int]:
    """Get the approved guides that are new or have changed. Return how many there are and how many are new."""
    from .community_games import COMMUNITY_GUIDES

    try:
        listing = updates._ask_github(f"contents/{FOLDER}?ref=main", timeout=timeout)
        if not isinstance(listing, list):  # not the same as an empty folder, which would take the guides away
            raise updates.UpdateError("GitHub gave no list of guides. Try again later.")
    except updates.UpdateError:
        with _lock:  # asked again tomorrow, not each time the page opens
            stored = _copy()
            stored["checked_at"] = int(time.time())
            _save(stored)
        raise
    wanted: dict[str, str] = {}
    for entry in listing[:_MOST_FILES]:
        entry = entry if isinstance(entry, dict) else {}
        name, sha = (str(entry.get(k) or "") for k in ("name", "sha"))
        if entry.get("type") == "file" and _FILE_NAME.fullmatch(name) and re.fullmatch(r"[0-9a-f]{40}", sha):
            wanted[name] = sha
    shipped = {guide_file(g): _git_sha(as_text(check(g)).encode()) for g in COMMUNITY_GUIDES}
    with _lock:
        before = _copy()
    have = {n: s for n, s in before["sha"].items() if wanted.get(n) == s}
    new: dict[str, dict[str, Any]] = {}
    refused = failed = 0
    trouble: updates.UpdateError | None = None
    for name, sha in wanted.items():
        if name in have or shipped.get(name) == sha:
            continue
        if name in before["fetched"]:  # the older one stays until the new one is here and right
            have[name] = before["sha"].get(name, "")
        if len(new) >= _MOST_AT_ONCE or failed >= _MOST_FAILED:
            continue
        try:
            raw = get(name, timeout=timeout)
            guide = read(raw, to_share=True)
            if _git_sha(raw) != sha or guide_file(guide) != name:
                raise GuideError(["This is not the guide that was asked for."])
        except updates.UpdateError as exc:
            trouble, failed = trouble or exc, failed + 1
            continue
        except GuideError:
            refused += 1  # it stays away, and the others still come
            continue
        failed = 0
        have.pop(name, None)
        new[name] = guide
    with _lock:
        stored = _copy()
        stored["fetched"] = {**{n: before["fetched"][n] for n in have}, **new}
        stored["sha"] = {**have, **{n: wanted[n] for n in new}}
        stored["checked_at"] = int(time.time())
        _save(stored)
    if trouble and not new:
        raise trouble
    return {"new": len(new), "all": len(stored["fetched"]), "refused": refused}


def status(*, enabled: bool) -> dict[str, Any]:
    data = _load()
    return {"enabled": enabled, "fetched": len(data["fetched"]), "own": len(data["own"]), "checked_at": data["checked_at"], "due": enabled and fetch_is_due()}


def describe_form(game: str, rules: dict[str, Any] | None, steam: str = "") -> dict[str, Any]:
    """Return what the form for a guide starts with: the person's own guide, what the app knows, or nothing."""
    mine = own(game, steam)
    if mine:
        return json.loads(as_text(mine))
    return _as_form(rules) if rules else {}


def _as_form(rules: dict[str, Any]) -> dict[str, Any]:
    """Return what the app knows about a game as the form for a guide has it."""
    from .guide_files import _LOADER, _PLACE

    start = {k: rules[k] for k in ("steam", "outside", "steps", "online", "copying_works", "workshop") if rules.get(k) not in (None, "", [])}
    start["places"] = [{k: v for k, v in p.items() if k in _PLACE} for p in rules["places"]]
    if rules.get("loader"):
        start["loader"] = {k: v for k, v in rules["loader"].items() if k in _LOADER}
    if rules["tool"]["name"]:
        start["tool"] = rules["tool"]
    return start
