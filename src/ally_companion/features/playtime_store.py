"""Play sessions on this computer: fetched from the handheld, kept as a copy for each handheld, never written back.

The copy is ``synced/<handheld>/playtime.json`` in the app's settings folder. It only ever grows, so sessions stay
readable while the handheld is asleep, and also after they were deleted there.
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..config import CompanionConfig
from ..safety import SafetyViolationError, parse_remote_json_result, write_bytes_atomic
from ..sync import synced_device_dir
from ..transport.base import HandheldTransport

COPY_FILE = "playtime.json"
FORMAT = 1
CHUNK_BYTES = 1024 * 1024
NOT_READ = "The handheld did not send its play time."
_YEAR_2000 = 946_684_800
_YEAR_2100 = 4_102_444_800
_ONE_AT_A_TIME = threading.Lock()

_FETCH_REMOTE = r"""
home = os.environ.get("ALLY_COMPANION_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".ally-companion")
folder = os.path.join(home, "playtime")

def answer(**more):
    print(json.dumps({"playtime_answer": True, **more}))
    sys.exit(0)

def number(entry):
    return entry["format"] if isinstance(entry, dict) and isinstance(entry.get("format"), int) else 0

state = {}
for attempt in range(10):
    try:
        with open(os.path.join(folder, "state.json"), "rb") as fh:
            state = json.loads(fh.read())
        break
    except PermissionError:
        time.sleep(0.1)  # Windows, in the moment in which the helper replaces this file
    except (OSError, ValueError):
        break
if number(state) > req["format"]:
    answer(ok=False, newer=True)
state = state if isinstance(state, dict) else {}
open_now = state.get("open")
out = {
    "playing": [*(open_now.values() if isinstance(open_now, dict) else []), *(state.get("waiting") or [])],
    "periods": state.get("periods") or [],
}

try:
    fh = open(os.path.join(folder, "sessions.jsonl"), "rb")
except FileNotFoundError:
    answer(ok=True, log="", start=0, next=0, text="", more=False, **out)
with fh:
    log = ""
    for line in fh:
        if line.startswith(b'{"format"'):
            try:
                about = json.loads(line)
            except ValueError:
                continue
            if number(about) > req["format"]:
                answer(ok=False, newer=True)
            log = str(about.get("log") or "")
    size, start = fh.tell(), req["next"]
    # Only go on from the last visit if this is still the same list, and the place is still the start of a line.
    if log != req["log"] or start > size:
        start = 0
    if start:
        fh.seek(start - 1)
        if fh.read(1) != b"\n":
            start = 0
    fh.seek(start)
    data = fh.read(req["chunk"]) + fh.readline()
data = data[: data.rfind(b"\n") + 1]  # a line that is just being written is for the next visit
answer(ok=True, log=log, start=start, next=start + len(data), text=data.decode("utf-8", "replace"), more=start + len(data) < size and bool(data), **out)
"""


def clean_session(raw: Any) -> dict[str, Any] | None:
    """Return one session with only the known fields, or None if it cannot be used. Any ``source`` is welcome."""
    if not isinstance(raw, dict):
        return None
    try:
        start, end, seconds = (float(raw[k]) for k in ("start", "end", "seconds"))
    except (KeyError, TypeError, ValueError):
        return None
    if not all(map(math.isfinite, (start, end, seconds))):
        return None
    start, end = round(start), round(end)
    seconds = min(round(seconds), end - start)
    if not raw.get("id") or not raw.get("game") or not _YEAR_2000 <= start < end <= _YEAR_2100 or seconds <= 0:
        return None
    offset = raw.get("utc_offset")
    return {
        "id": str(raw["id"]),
        "game": str(raw["game"]),
        "store": str(raw.get("store") or ""),
        "store_id": str(raw.get("store_id") or ""),
        "start": start,
        "end": end,
        "seconds": seconds,
        "source": str(raw.get("source") or "tracker"),
        "utc_offset": offset if type(offset) is int and abs(offset) <= 14 * 60 else None,
    }


def merge_sessions(known: Iterable[dict[str, Any]], more: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join two lists of sessions, in the order they were played. The same session is never in it twice."""
    merged = {(s["source"], s["id"]): s for s in known}
    for session in more:
        merged.setdefault((session["source"], session["id"]), session)
    return sorted(merged.values(), key=lambda s: (s["start"], s["id"]))


def _clean_periods(raw: Any) -> list[list[float]]:
    out = []
    for period in raw if isinstance(raw, list) else []:
        with contextlib.suppress(TypeError, ValueError):
            start, end = map(float, period)
            if start < end < math.inf:
                out.append([start, end])
    return out


def _empty_copy() -> dict[str, Any]:
    return {"format": FORMAT, "log": "", "next": 0, "fetched_at": 0, "damaged": 0, "sessions": [], "playing": [], "periods": []}


def _copy_path(cfg: CompanionConfig | None, config_directory: Path | None) -> Path:
    return synced_device_dir(cfg=cfg, config_directory=config_directory) / COPY_FILE


def _load_copy(path: Path) -> tuple[dict[str, Any], bool]:
    """Return the copy, and whether it may be replaced. One from a newer version of the app may not."""
    try:
        saved = json.loads(path.read_bytes())
        if isinstance(saved.get("format"), int) and saved["format"] > FORMAT:
            return _empty_copy(), False
        copy = {**_empty_copy(), **{k: v for k, v in saved.items() if type(v) is type(_empty_copy().get(k))}}
        copy["fetched_at"] = float(saved["fetched_at"])
        copy["sessions"] = merge_sessions([], filter(None, map(clean_session, saved["sessions"])))
        copy["playing"] = [s for s in map(clean_session, copy["playing"]) if s]
        copy["periods"] = _clean_periods(copy["periods"])
        return copy, True
    except FileNotFoundError:
        return _empty_copy(), True
    except (ValueError, KeyError, TypeError, AttributeError):
        # Everything is fetched again. The damaged file is kept, in case it is the only place with old sessions.
        with contextlib.suppress(OSError):
            os.replace(path, path.with_name(f"playtime.damaged-{int(time.time())}.json"))
        return _empty_copy(), True


def _fetch(transport: HandheldTransport, copy: dict[str, Any], now: float) -> int:
    """Add what is new on the handheld to ``copy``, once all of it has arrived. Return the number of new sessions."""
    before = len(copy["sessions"])
    fresh: list[dict[str, Any]] = []
    while True:
        request = json.dumps({"log": copy["log"], "next": copy["next"], "chunk": CHUNK_BYTES, "format": FORMAT})
        script = f"import json, os, sys, time\nreq = json.loads({json.dumps(request)})\n{_FETCH_REMOTE}"
        out = parse_remote_json_result(transport.run_python(script, timeout=30), NOT_READ)
        if out.get("playtime_answer") is not True:
            raise SafetyViolationError(NOT_READ)
        if out.get("newer"):
            raise SafetyViolationError(
                "The play time on the handheld was saved by a newer version of Ally Companion. Update the app on this computer."
            )
        if not out["start"]:
            copy["damaged"] = 0  # counted from the first line again
        for line in str(out["text"]).split("\n"):
            if not line.strip():
                continue
            entry = None
            with contextlib.suppress(ValueError):
                entry = json.loads(line)
            session = clean_session(entry)
            if session:
                fresh.append(session)
            elif not (isinstance(entry, dict) and "format" in entry):
                copy["damaged"] += 1
        copy.update(log=str(out["log"]), next=int(out["next"]))
        if not out["more"]:
            break
    copy["sessions"] = merge_sessions(copy["sessions"], fresh)
    copy["playing"] = [s for s in map(clean_session, out["playing"]) if s]
    # Data deleted on the handheld begins new periods there. The sessions from before stay, so their periods stay too.
    copy["periods"] = _join_periods([*copy["periods"], *_clean_periods(out["periods"])])
    copy["fetched_at"] = now
    return len(copy["sessions"]) - before


def _join_periods(periods: list[list[float]]) -> list[list[float]]:
    joined: list[list[float]] = []
    for start, end in sorted(periods):
        if joined and start <= joined[-1][1]:
            joined[-1][1] = max(joined[-1][1], end)
        else:
            joined.append([start, end])
    return joined


def age_text(seconds: float) -> str:
    """Say how old something is, such as "3 hours ago"."""
    for name, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        count = int(seconds // size)
        if count >= 1:
            return f"{count} {name}{'' if count == 1 else 's'} ago"
    return "just now"


def read_playtime(
    transport: HandheldTransport | None,
    *,
    cfg: CompanionConfig | None = None,
    config_directory: Path | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Return all known sessions, with what is new on the handheld. Without a ``transport`` only the copy is read.

    An unreachable handheld is no error: ``from_copy`` is then true, and ``note`` says how old the copy is.
    """
    now = time.time() if now is None else now
    path = _copy_path(cfg, config_directory)
    problem, new, fetched = "", 0, False
    with _ONE_AT_A_TIME:
        copy, may_write = _load_copy(path)
        if transport is not None:
            try:
                new, fetched = _fetch(transport, copy, now), True
            except (SafetyViolationError, OSError, KeyError, TypeError, ValueError) as exc:
                problem = str(exc) if isinstance(exc, SafetyViolationError) else NOT_READ
        if fetched and may_write:
            write_bytes_atomic(path, json.dumps(copy, separators=(",", ":")).encode("ascii"))
    if not may_write:
        extra = "The copy on this computer was saved by a newer version of Ally Companion, so it was left as it is."
        problem = f"{problem} {extra}".strip()
    age = max(0.0, now - copy["fetched_at"]) if copy["fetched_at"] else None
    if not fetched and may_write:
        seen = f"This is what was known {age_text(age)}." if age is not None else "No play time was fetched to this computer yet."
        note = f"{problem} {seen}".strip()
    else:
        note = problem
    return {
        "ok": True,
        # What is being played right now counts too, until the finished session with the same id takes its place.
        "sessions": merge_sessions(copy["sessions"], copy["playing"]),
        "tracked": copy["periods"],
        "from_copy": not fetched,
        "fetched_at": copy["fetched_at"],
        "age_seconds": None if age is None else int(age),
        "new_sessions": new,
        "damaged_lines": copy["damaged"],
        "problem": problem,
        "note": note,
    }


def delete_copy(*, cfg: CompanionConfig | None = None, config_directory: Path | None = None) -> bool:
    """Delete this computer's copy, for a person who deletes the play time on the handheld too."""
    path = _copy_path(cfg, config_directory)
    with _ONE_AT_A_TIME:
        existed = path.exists()
        path.unlink(missing_ok=True)
        for damaged in path.parent.glob("playtime.damaged-*.json"):
            damaged.unlink(missing_ok=True)
    return existed


__all__ = ["age_text", "clean_session", "delete_copy", "merge_sessions", "read_playtime"]
