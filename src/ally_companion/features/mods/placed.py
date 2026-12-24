"""Mods for games this app has no rules for: the person chooses the folder of the game that a mod's files go into.

Such a mod may replace the game's own files, so turning it off or removing it has to bring those back. Everything about
it is in ``<game>/.ally_companion_mods/placed/<mod>``, on the same drive as the game:

- ``mod.json``: its files with their SHA-256, and whether it is on. ``lost`` are files the game has replaced since with
  its own: those belong to the game from then on. ``missing`` are files of the mod that are nowhere any more.
- ``off``: its files while it is turned off.
- ``originals``: the game's own files it replaced, while it is on.
- ``older``: originals that the game replaced itself in the meantime, for example in an update. They go into the backup
  when the mod is removed.

Files are only renamed between these places. There is one operation: turn the mod there is off, set it aside, put another
one (or none) in its place, turn that on. Adding, updating, removing and undoing are all this, and a failure in the middle
takes every step back. If a step can't be taken back, the rest stays as it is: the mod is then listed as unfinished, and
turning it off or on later completes it. A checksum decides whether a file is the mod's, not its name. Versions before 1.4.0 do not see these mods, so they cannot switch them the wrong way.
"""

from __future__ import annotations

import json
import posixpath
import re
import secrets
import tempfile
from pathlib import Path
from typing import Any

from ...discovery.anti_cheat import ANTI_CHEAT_SCAN_REMOTE_PY
from ...discovery.paths import discover_environment
from ...safety import (
    REMOTE_WIN_LONG_PATH_PREAMBLE,
    SafetyViolationError,
    assert_safe_archive_member,
    json_int,
    parse_remote_json_result,
    validate_single_folder_name,
)
from ...safety import (
    join_remote_target_path as _join_remote_path,
)
from ...transport.base import DEFAULT_TRANSFER_CHUNK_SIZE, HandheldTransport
from .archive import (
    MAX_UNCOMPRESSED_BYTES,
    inspect_mod_archive,
    parse_fomod_xml,
    plan_fomod_install,
    read_fomod_xml_from_archive,
)
from .common import (
    REMOTE_MOD_STATE_SNIPPET,
    _game_folder,
    _is_archive_clutter_member,
    _run_mod_change,
    _validate_remote_target_allow_posix,
    repack,
)
from .discovery import is_anti_cheat_protected
from .game_rules import rules_for
from .known_games import ANTI_CHEAT_STEAM_IDS

# Runs on the handheld after REMOTE_MOD_STATE_SNIPPET. The scripts in engines.py have it too.
PLACED_SNIPPET = r"""
import datetime as _pl_dt, zipfile as _pl_zip

def _placed_root(game):
    return os.path.join(game, ".ally_companion_mods", "placed")

def _placed_parts(rel):
    # The parts of a path inside the game's folder. Anything that could lead out of it, or that Windows refuses, raises.
    parts = str(rel).replace("\\", "/").split("/")
    devices = {"CON", "PRN", "AUX", "NUL"} | {f"{d}{i}" for d in ("COM", "LPT") for i in range(1, 10)}
    for p in parts:
        bad = not p or p in (".", "..") or p.endswith((".", " ")) or any(ord(c) < 32 or c in '<>:"|?*' for c in p)
        if bad or p.split(".", 1)[0].strip().upper() in devices or p.lower() == ".ally_companion_mods":
            raise RuntimeError(f"This is not a name for a file in the game's folder: {rel!r}")
    return parts

def _placed_read(home):
    # What is written down about one mod, or None if there is none.
    try:
        with open(os.path.join(home, "mod.json"), encoding="utf-8") as fh:
            meta = json.load(fh)
        if not isinstance(meta, dict) or not isinstance(meta.get("files"), dict) or not meta["files"]:
            raise ValueError
    except FileNotFoundError:
        return None
    except ValueError:
        raise RuntimeError(f"The app's own notes about {os.path.basename(home)} are damaged, so it was left alone. They are in {home}.") from None
    for rel in meta["files"]:
        _placed_parts(rel)
    return meta

def _placed_homes(game):
    root = _placed_root(game)
    if not _safe_isdir(root) or _safe_islink(root) or _safe_islink(os.path.dirname(root)):
        return []
    homes = [(n, os.path.join(root, n)) for n in sorted(os.listdir(root)) if not n.startswith(".")]
    return [(n, h) for n, h in homes if _safe_isdir(h) and not _safe_islink(h)]

def _placed_all(game):
    # Damaged notes about one mod must not stop the others from working.
    found = []
    for name, home in _placed_homes(game):
        try:
            meta = _placed_read(home)
        except (OSError, RuntimeError):
            continue
        if meta:
            found.append((name, home, meta))
    return found

def _placed_find(game, name):
    for n, home in _placed_homes(game):
        if n.lower() == name.lower():
            meta = _placed_read(home)
            return (home, meta) if meta else None
    return None

def _placed_no_links(game, path):
    # A linked folder leads somewhere else, so nothing is moved through one.
    cur = os.path.dirname(path)
    while _path_key(cur) != _path_key(game):
        if _safe_islink(cur):
            raise RuntimeError(f"{cur} is a link to another place, so nothing was changed.")
        up = os.path.dirname(cur)
        if up == cur:
            raise RuntimeError(f"{path} is not in the game's folder.")
        cur = up

def _placed_places(game, home, rel):
    parts = _placed_parts(rel)
    live = os.path.join(game, *parts)
    _placed_no_links(game, live)
    return live, os.path.join(home, "off", *parts), os.path.join(home, "originals", *parts), os.path.join(home, "older", *parts)

def _placed_blocked(live):
    return os.path.isdir(live) or _safe_islink(live)

def _placed_move(src, dst, journal):
    if os.path.lexists(dst):
        raise RuntimeError(f"{dst} is already there.")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    _move_item(src, dst)
    journal.append(("move", src, dst, "in order"))

def _placed_note(home, meta, journal, **changes):
    path = os.path.join(home, "mod.json")
    journal.append(("meta", path, dict(meta), "in order"))
    meta.update(changes)
    _write_json_atomic(path, meta)

# Files that a game writes itself. What someone set in a mod's own settings stays with the mod.
_PLACED_SETTINGS = (".cfg", ".ini", ".toml")

def _placed_files(meta):
    lost = {*(meta.get("lost") or []), *(meta.get("missing") or [])}
    return [rel for rel in meta["files"] if rel not in lost]

def _placed_as_named(path, seen):
    # Windows does not care about capital letters in names, but a file should get back exactly the name it had.
    folder, name = os.path.split(path)
    if folder not in seen:
        seen[folder] = {n.lower(): n for n in os.listdir(folder)}
    return os.path.join(folder, seen[folder].get(name.lower(), name))

def _placed_is_mine(live, rel, meta):
    return os.path.isfile(live) and not _safe_islink(live) and _sha256(live) == meta["files"][rel]

def _placed_half_done(game, home, meta):
    # Whether a switch was cut off in the middle. Switching either way finishes it.
    for rel in _placed_files(meta):
        live, off, original, _older = _placed_places(game, home, rel)
        there = os.path.isfile(off)
        if there if meta.get("enabled") else os.path.isfile(original) or (not there and _placed_is_mine(live, rel, meta)):
            return True
    return False

def _placed_in_use(game, home, meta):
    try:
        return bool(meta.get("enabled")) or _placed_half_done(game, home, meta)
    except RuntimeError:
        return True

def _placed_older(original, older, journal):
    # The game brought its own newer file, so this original must not come back over it. It is kept until the mod is removed.
    if os.path.lexists(older):
        _placed_move(older, _safe_temp_sibling(older, f".{os.getpid()}.{len(journal)}"), journal)
    _placed_move(original, older, journal)

def _placed_on(game, home, meta, journal):
    mine, seen = {rel.lower() for rel in _placed_files(meta)}, {}
    for name, other_home, other in _placed_all(game):
        if _path_key(other_home) != _path_key(home):
            both = sorted(r for r in _placed_files(other) if r.lower() in mine)
            if both and _placed_in_use(game, other_home, other):
                raise RuntimeError(f"{name} uses the same file, {both[0]}. Turn {name} off first.")
    missing = list(meta.get("missing") or [])
    for rel in _placed_files(meta):
        live, off, _original, _older = _placed_places(game, home, rel)
        if not (os.path.isfile(off) or meta.get("enabled") or _placed_is_mine(live, rel, meta)):
            missing.append(rel)
    gone = [rel for rel in missing if not rel.lower().endswith(_PLACED_SETTINGS)]
    if gone:
        raise RuntimeError(f"A file of this mod is missing: {gone[0]}. Virus protection may have removed it. Remove the mod and add it again.")
    if missing != list(meta.get("missing") or []):
        _placed_note(home, meta, journal, missing=missing)  # settings someone deleted, to start afresh
    made = [d for d in meta.get("made") or [] if isinstance(d, str)]
    for rel in _placed_files(meta):
        live, off, original, older = _placed_places(game, home, rel)
        if _placed_blocked(live):
            raise RuntimeError(f"The game has a folder or a link called {rel} where the mod has a file.")
        if not os.path.isfile(off):
            continue  # in place already, after a switch that was cut off
        if os.path.lexists(live):
            if os.path.lexists(original):
                _placed_older(original, older, journal)
            named = _placed_as_named(live, seen)
            _placed_move(named, os.path.join(os.path.dirname(original), os.path.basename(named)), journal)
        parts = _placed_parts(rel)[:-1]
        for depth in range(1, len(parts) + 1):
            folder = "/".join(parts[:depth])
            if not os.path.isdir(os.path.join(game, *parts[:depth])) and folder not in made:
                made.append(folder)
        _placed_move(off, live, journal)
    _placed_note(home, meta, journal, enabled=True, made=made)

def _placed_off(game, home, meta, journal):
    # Returns the files that something else changed since: they stay as they are, because the newest one counts. Only
    # settings that the mod itself brought go with it. Each is ["stays", file] or ["goes", file].
    changed, seen = [], {}
    for rel in _placed_files(meta):
        live, off, original, older = _placed_places(game, home, rel)
        has_original = os.path.isfile(original)
        if os.path.lexists(live) and not os.path.isfile(off):
            sha = "" if _placed_blocked(live) else _sha256(live)
            if sha != meta["files"][rel]:
                if sha and meta.get("enabled") and not has_original and rel.lower().endswith(_PLACED_SETTINGS):
                    changed.append(["goes", rel])
                    _placed_note(home, meta, journal, files={**meta["files"], rel: sha})
                else:
                    changed.append(["stays", rel])
                    # Written down first: cut off after this, the game's new file must not be taken for the mod's.
                    _placed_note(home, meta, journal, lost=[*(meta.get("lost") or []), rel])
                    if has_original:
                        _placed_older(original, older, journal)
                    continue
            _placed_move(live, off, journal)
        elif not os.path.lexists(live) and not os.path.isfile(off):
            # Written down first as well: the original that comes back now must not be taken for the mod's file.
            _placed_note(home, meta, journal, missing=[*(meta.get("missing") or []), rel])
        if has_original:
            if os.path.lexists(live):
                _placed_older(original, older, journal)
            else:
                named = _placed_as_named(original, seen)
                _placed_move(named, os.path.join(os.path.dirname(live), os.path.basename(named)), journal)
    left = []
    for folder in sorted(meta.get("made") or [], key=len, reverse=True):
        path = os.path.join(game, *_placed_parts(folder))
        try:
            if not _safe_islink(path):
                os.rmdir(path)
        except OSError:
            if os.path.isdir(path):
                left.append(folder)  # something else is in it now
    _placed_note(home, meta, journal, enabled=False, made=left)
    return changed

def _placed_switch(game, home, meta, on, journal):
    if not on:
        return _placed_off(game, home, meta, journal)
    _placed_on(game, home, meta, journal)
    return []

def _placed_why(exc):
    # In plain words, for the two things that go wrong most.
    code, windows = getattr(exc, "errno", None), getattr(exc, "winerror", None)
    if code == errno.ENOSPC or windows == 112:
        return "The drive is full."
    if isinstance(exc, PermissionError) or windows in (5, 32, 33):
        what = os.path.basename(str(getattr(exc, "filename", "") or "")) or "A file"
        return f"{what} is in use or protected. Close the game and anything else that uses its files, then try again."
    return str(exc)

def _placed_undone(journal):
    failed = _undo_journal(journal)
    return failed, _undo_note(failed) + (" Close the game, then turn the mod off to finish this." if failed else "")

def _placed_switch_safely(game, home, meta, on):
    journal = []
    try:
        # Settings that go with a mod come back with it, so that is only worth telling when the mod itself goes.
        return [c for c in _placed_switch(game, home, meta, on, journal) if c[0] == "stays"]
    except Exception as exc:
        raise RuntimeError(f"{_placed_why(exc)} {_placed_undone(journal)[1]}") from exc

def _placed_kept(path, folders=("originals", "older")):
    # Originals of the game in a folder of this app.
    return [os.path.join(r, f) for d in folders for r, _dirs, files in os.walk(os.path.join(path, d)) for f in files]

def _placed_clear(path, backed_up=False):
    # Only for folders of this app that hold nothing needed any more.
    # What is in "older" of a new mod came from a backup, so that one is still there.
    kept = [] if backed_up else _placed_kept(path, ("originals",) if os.path.basename(path).startswith(".new-") else ("originals", "older"))
    if os.path.isdir(path) and not _safe_islink(path) and not kept:
        try:
            os.remove(os.path.join(path, "mod.json"))  # first, so that a power cut now does not leave half a mod behind
        except OSError:
            pass
        shutil.rmtree(path, onerror=_clear_ro)

def _placed_left_behind(game, staged):
    # A power cut can leave folders this app works in. A mod that was set aside comes back, turned off.
    root = _placed_root(game)
    for name in sorted(os.listdir(root)) if _safe_isdir(root) else []:
        path = os.path.join(root, name)
        if not name.startswith((".new-", ".aside-")) or path == staged or _safe_islink(path):
            continue
        if name.startswith(".aside-"):
            try:
                own = _placed_parts((_placed_read(path) or {}).get("mod_name") or "")
                if len(own) == 1 and not os.path.lexists(os.path.join(root, own[0])) and any(f for _r, _d, f in os.walk(os.path.join(path, "off"))):
                    os.rename(path, os.path.join(root, own[0]))
                    continue
            except OSError:
                continue  # in use just now, so the next change tries again
            except RuntimeError:
                pass
        _placed_clear(path)

def _placed_copy(src, dst):
    # Stored on the drive before anything else happens.
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.copyfile(src, dst)
    with open(dst, "rb+") as fh:
        os.fsync(fh.fileno())

def _placed_tidy(game):
    for folder in (_placed_root(game), os.path.dirname(_placed_root(game))):
        try:
            os.rmdir(folder)
        except OSError:
            pass

def _placed_replace(game, name, staged, on, *, backups, label, game_name):
    # Turns the mod off that is there, backs it up and puts the staged one (or none) in its place.
    if _safe_islink(_placed_root(game)) or _safe_islink(os.path.dirname(_placed_root(game))):
        raise RuntimeError("The app's own folder in the game is a link to another place, so nothing was changed.")
    _placed_left_behind(game, staged)
    now = _placed_find(game, name)
    home = now[0] if now else os.path.join(_placed_root(game), name)
    before = dict(now[1]) if now else None
    if before is None and staged is None:
        raise RuntimeError(f"{name} is no longer there. Choose Refresh.")
    aside = os.path.join(_placed_root(game), f".aside-{os.urandom(4).hex()}")
    journal, changed, entry = [], [], ""
    try:
        if before is not None and (before.get("enabled") or _placed_half_done(game, home, now[1])):
            changed = _placed_off(game, home, now[1], journal)
        entry = _placed_back_up(game, name, home, before, changed, backups, label, game_name)
        if before is not None:
            _placed_move(home, aside, journal)
        if staged is not None:
            _placed_move(staged, home, journal)
            if on:
                _placed_on(game, home, _placed_read(home), journal)
    except BaseException as exc:
        failed, said = _placed_undone(journal)
        if entry and not failed:
            shutil.rmtree(entry, onerror=_clear_ro)
        if not isinstance(exc, Exception):
            raise
        raise RuntimeError(f"{_placed_why(exc)} {said}") from exc
    try:
        _placed_clear(aside, backed_up=True)
    except OSError:
        pass
    _placed_tidy(game)
    return os.path.basename(entry), changed

def _placed_back_up(game, name, home, before, changed, backups, label, game_name):
    # The mod's files, which are all in "off" now, and what is needed to bring them back.
    stamp = _pl_dt.datetime.now().astimezone()
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_") or "mod"
    entry = base = os.path.join(backups, f"{stamp:%Y%m%d_%H%M%S}_{label}_{safe}")
    n = 1
    while os.path.exists(entry):
        entry, n = f"{base}_{n}", n + 1
    os.makedirs(os.path.join(entry, "files"))
    try:
        kept = {}
        for rel in (before or {}).get("files") or {}:
            off = os.path.join(home, "off", *_placed_parts(rel))
            if os.path.isfile(off):
                kept[rel] = f"{len(kept)}.bak"
                _placed_copy(off, os.path.join(entry, "files", kept[rel]))
        sums = {rel: _sha256(os.path.join(entry, "files", b)) for rel, b in kept.items()}
        older = {}
        for path in _placed_kept(home) if before else []:
            rel = os.path.relpath(path, home).replace("\\", "/").split("/", 1)[1]
            older[f"{len(older)}.old"] = rel
            _placed_copy(path, os.path.join(entry, "files", f"{len(older) - 1}.old"))
        _write_json_atomic(os.path.join(entry, "manifest.json"), {
            "backup_id": os.path.basename(entry), "action": f"mod_{label}_{safe}", "game_name": game_name, "mod_name": name,
            "target": game, "created_at": stamp.isoformat(timespec="seconds"),
            # No "entries" and "created_files": versions before 1.4.0 then refuse this backup instead of undoing half of it.
            "placed": {"before": before, "files": kept, "sha256": sums, "older": older},
        })
    except BaseException:
        shutil.rmtree(entry, ignore_errors=True)
        raise
    return entry

def _placed_stage(game):
    path = os.path.join(_placed_root(game), f".new-{os.urandom(4).hex()}")
    os.makedirs(os.path.join(path, "off"))
    return path

def _placed_undo(manifest, entry_dir, backups, dry_run):
    note, game, name = manifest["placed"], str(manifest["target"]), str(manifest["mod_name"])
    before, kept = note.get("before"), note.get("files") or {}
    if len(_placed_parts(name)) != 1:
        raise RuntimeError("This mod backup is damaged.")
    now = _placed_find(game, name)
    if now is None and before is None:
        raise RuntimeError(f"{name} is not there any more, so there is nothing to undo.")
    if not os.path.isdir(game):
        raise RuntimeError(f"The game's folder is not there any more: {game}")
    for rel, b in kept.items():
        _placed_parts(rel)
        src = os.path.join(entry_dir, "files", os.path.basename(str(b)))
        if not os.path.isfile(src) or _sha256(src) != note["sha256"].get(rel):
            raise RuntimeError(f"A file in this backup is missing or damaged ({rel}), so nothing was undone.")
    files = [os.path.join(game, *_placed_parts(r)) for r in (kept or (now[1]["files"] if now else {}))]
    if dry_run:
        return {"file_count": len(files), "files": files}
    unread = []
    if anti_cheat_in(game, unread) or unread:
        raise RuntimeError("Anti-cheat was found in this game's folder, or it could not be checked, so nothing was changed.")
    staged = None
    try:
        if before is not None:
            if not kept:
                raise RuntimeError(f"The game or you had replaced every file of this mod, so there is nothing to bring back. The game's earlier files are in {entry_dir}.")
            staged = _placed_stage(game)
            for rel, b in kept.items():
                _placed_copy(os.path.join(entry_dir, "files", os.path.basename(str(b))), os.path.join(staged, "off", *_placed_parts(rel)))
            for b, rel in (note.get("older") or {}).items():
                _placed_copy(os.path.join(entry_dir, "files", os.path.basename(str(b))), os.path.join(staged, "older", *_placed_parts(rel)))
            meta = {**before, "mod_name": name, "files": {r: note["sha256"][r] for r in kept}, "enabled": False, "made": [], "lost": [], "missing": []}
            _write_json_atomic(os.path.join(staged, "mod.json"), meta)
        pre, changed = _placed_replace(
            game, name, staged, bool((before or {}).get("enabled")), backups=backups, label="pre_rollback",
            game_name=str(manifest.get("game_name") or ""),
        )
    finally:
        if staged:
            _placed_clear(staged)
            _placed_tidy(game)
    return {"restored_count": len(files), "restored_files": files, "pre_rollback_backup_id": pre, "changed": changed}

def _placed_rows(game):
    rows = []
    for name, home in _placed_homes(game):
        row = {"name": name, "enabled": False, "is_dir": True, "path": home, "placed": True, "folder": "", "file_count": 0, "unfinished": False}
        try:
            meta = _placed_read(home)
            if not meta:
                continue
            row.update(enabled=bool(meta.get("enabled")), folder=str(meta.get("folder") or ""), file_count=len(_placed_files(meta)))
            row["path"] = os.path.join(game, *_placed_folder(meta))
            row["unfinished"] = _placed_half_done(game, home, meta)
        except (OSError, RuntimeError) as exc:
            row["problem"] = str(exc)
        rows.append(row)
    return rows

def _placed_folder(meta):
    folder = str(meta.get("folder") or "")
    return _placed_parts(folder) if folder else []

def _placed_claims(game, folder):
    # The names directly in this folder that hold nothing but files of these mods, or that these mods made, so that they
    # are not listed a second time.
    top, claims, mine, made = _path_key(folder), {}, set(), set()
    for _name, _home, meta in _placed_all(game):
        made |= {_path_key(os.path.join(game, *_placed_parts(d))).lower() for d in meta.get("made") or []}
        for rel in _placed_files(meta):
            live = os.path.join(game, *_placed_parts(rel))
            mine.add(_path_key(live).lower())
            while _path_key(os.path.dirname(live)) != top and _path_key(live) != _path_key(game):
                live = os.path.dirname(live)
            if _path_key(live) != _path_key(game):
                claims[os.path.basename(live).lower()] = live
    return {n for n, p in claims.items() if os.path.lexists(p) and (_path_key(p).lower() in made or all(_path_key(os.path.join(r, f)).lower() in mine for r, _d, files in os.walk(p) for f in files))}

def _placed_keep_out(game, paths):
    # Another kind of mod must not be moved while a file of these mods is in it, or in place of its own.
    wanted = [_path_key(p).lower() for p in paths]
    for name, home, meta in _placed_all(game):
        lives = [_path_key(os.path.join(game, *_placed_parts(rel))).lower() for rel in _placed_files(meta)]
        if any(v == w or v.startswith(w + os.sep) for v in lives for w in wanted) and _placed_in_use(game, home, meta):
            raise RuntimeError(f"{name} has files in this mod. Turn {name} off first.")
"""

_LOOK = r"""
def look_around(game):
    # The game's folders, and what else tells where its mods may go. Reads names only.
    skip = {".ally_companion_mods", "__pycache__", "$recycle.bin", ".git"}
    folders, programs, marks, queue = [], set(), {}, [("", 0)]
    end = time.monotonic() + 8
    while queue and len(folders) < 2500 and time.monotonic() < end:
        rel, depth = queue.pop(0)
        try:
            with os.scandir(os.path.join(game, *rel.split("/")) if rel else game) as found:
                entries = sorted(((e.name, e.is_dir(follow_symlinks=False)) for e in found), key=lambda e: e[0].lower())
        except OSError:
            continue
        for name, is_dir in entries:
            low, path = name.lower(), f"{rel}/{name}" if rel else name
            if is_dir:
                if low in skip or _safe_islink(os.path.join(game, *path.split("/"))):
                    continue
                folders.append(path)
                if depth < 5:
                    queue.append((path, depth + 1))
                if low in ("melonloader", "reframework", "ue4ss"):
                    marks.setdefault(low, path)
                elif low == "core" and rel.lower().endswith("bepinex"):
                    marks.setdefault("bepinex", rel)
                elif low == "paks" and rel.lower().endswith("content"):
                    marks.setdefault("paks", path)
            elif low.endswith(".exe"):
                programs.add(rel)
            elif low == "ue4ss.dll":
                marks.setdefault("ue4ss", rel)
            elif low in ("unityplayer.dll", "gameassembly.dll"):
                marks.setdefault("unity", rel)
    used = [m for _n, _h, m in _placed_all(game)]
    used.sort(key=lambda m: str(m.get("added_at") or ""), reverse=True)
    return {
        "folders": folders, "all": not queue, "marks": marks, "programs": sorted(programs),
        "used": list(dict.fromkeys(str(m.get("folder") or "") for m in used)),
    }

unread = []
found = anti_cheat_in(game, unread)
if not os.path.isdir(game):
    print(json.dumps({"ok": False, "error": "The game's folder is not there. Choose Refresh."}))
elif found or unread:
    print(json.dumps({"ok": True, "anti_cheat": "found" if found else "unknown"}))
else:
    print(json.dumps({"ok": True, "anti_cheat": "none", **look_around(game)}))
"""

_CHECK = r"""
def check(game, name, files):
    mine = _placed_find(game, name)
    own = {r.lower() for r in _placed_files(mine[1])} if mine and mine[1].get("enabled") else set()
    wanted, replaced, taken = {f.lower() for f in files}, [], ""
    for rel in files:
        live = os.path.join(game, *_placed_parts(rel))
        _placed_no_links(game, live)
        if _placed_blocked(live):
            raise RuntimeError(f"The game has a folder or a link called {rel} where the mod has a file. Choose another folder.")
        if os.path.lexists(live) and rel.lower() not in own:
            replaced.append(rel)
    for other, _home, meta in _placed_all(game):
        if other.lower() != name.lower() and any(r.lower() in wanted for r in _placed_files(meta)) and _placed_in_use(game, _home, meta):
            taken = other
    return {"ok": True, "replaced": replaced, "updates": bool(mine), "taken_by": taken}

try:
    print(json.dumps(check(game, name, files)))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
"""

_ADD = r"""
staged, made_new = None, False
try:
    unread = []
    if anti_cheat_in(game, unread) or unread:
        raise RuntimeError("Anti-cheat was found in this game's folder, or it could not be checked, so nothing was changed.")
    if not os.path.isdir(game) or _safe_islink(game):
        raise RuntimeError("The game's folder is not there. Choose Refresh.")
    if not os.path.isfile(upload) or _safe_islink(upload):
        raise RuntimeError("The mod did not reach the handheld. Try again.")
    staged = _placed_stage(game)
    files = {}
    with _pl_zip.ZipFile(upload) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            live, _o, _orig, _old = _placed_places(game, staged, info.filename)
            rel = "/".join(_placed_parts(info.filename))
            if rel.lower() in {f.lower() for f in files}:
                raise RuntimeError(f"The mod holds {rel} twice.")
            dst = os.path.join(staged, "off", *rel.split("/"))
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            with zf.open(info) as src, open(dst, "wb") as out:
                shutil.copyfileobj(src, out, 1024 * 1024)
                out.flush()
                os.fsync(out.fileno())
            files[rel] = _sha256(dst)
    _write_json_atomic(os.path.join(staged, "mod.json"), {
        "mod_name": name, "folder": folder, "files": files, "enabled": False, "made": [],
        "added_at": _pl_dt.datetime.now().astimezone().isoformat(timespec="seconds"),
    })
    backup, changed = _placed_replace(game, name, staged, True, backups=backups, label="place", game_name=game_name)
    print(json.dumps({"ok": True, "installed_files": len(files), "backup_id": backup, "changed": changed}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": _placed_why(exc)}))
finally:
    if staged:
        _placed_clear(staged)
        _placed_tidy(game)
    try:
        os.remove(upload)
    except OSError:
        pass
"""


def script(body: str, **values: Any) -> str:
    """Return a script for the handheld that starts with these values."""
    # json.loads and not the text itself: Python does not know "true" and "null".
    given = "".join(f"{name} = json.loads({json.dumps(json.dumps(value))})\n" for name, value in values.items())
    return (
        "import json, os, time\n" + REMOTE_WIN_LONG_PATH_PREAMBLE + "\nenable_remote_win_long_paths()\n"
        + REMOTE_MOD_STATE_SNIPPET + PLACED_SNIPPET + ANTI_CHEAT_SCAN_REMOTE_PY + "\n" + given + body
    )


# --- Where to put it ---------------------------------------------------------------------------------------------

_PROGRAMS = (".exe", ".dll", ".asi", ".bat", ".cmd", ".ps1", ".vbs", ".msi", ".scr", ".com")
_SAYS_NOTHING = {"docs", "doc", "readme", "images", "screenshots", "licenses"}
_MODS_FOLDERS = {"mods", "mod", "modules", "extensions", "~mods"}
# Nexus Mods adds its own numbers to a file's name: "Better Maps-1234-1-0-2-1766500000". They change with each version.
_NEXUS_NUMBERS = re.compile(r"-\d+(?:-[0-9A-Za-z]+)*-\d{9,}(?:\s*\(\d+\))?$")


def mod_name_of(archive: str) -> str:
    """Return the name a mod gets, the same for each version of a file from Nexus Mods."""
    stem = Path(archive).stem
    return validate_single_folder_name(_NEXUS_NUMBERS.sub("", stem).strip(" .-_") or stem, "mod name")


def clean_folder(folder: str) -> str:
    """Return a folder inside the game as ``a/b``, or nothing for the game's main folder. Refuses any other place."""
    text = (folder or "").strip().replace("\\", "/").strip("/")
    if text in ("", "."):
        return ""
    try:
        clean = "" if ":" in text or (folder or "").strip().startswith(("/", "\\")) else assert_safe_archive_member(text)
    except SafetyViolationError:
        clean = ""
    if not clean:
        raise SafetyViolationError("Choose a folder inside the game's folder, such as Data/Mods.")
    if ".ally_companion_mods" in clean.lower().split("/"):
        raise SafetyViolationError("This folder belongs to Ally Companion. Choose another one.")
    return clean


def wrapper_of(members: list[str]) -> str:
    """Return the one folder that holds everything in the mod file, if there is one."""
    tops = {m.split("/", 1)[0].lower() for m in members}
    return members[0].split("/", 1)[0] if len(tops) == 1 and all("/" in m for m in members) else ""


def end_places(members: list[str], *, name: str, folder: str, own_folder: bool | None) -> list[str]:
    """Return where each file ends up, as a path in the game's folder.

    ``own_folder`` keeps the one folder the mod came in, or makes one for loose files. False leaves that folder out.
    None takes the files as the mod file has them.
    """
    wrapper = wrapper_of(members)
    if wrapper and own_folder is False:
        members = [m.split("/", 1)[1] for m in members]
    elif own_folder and not wrapper:
        members = [f"{name}/{m}" for m in members]
    return [assert_safe_archive_member(posixpath.join(folder, m)) for m in members]


def _tops(members: list[str]) -> set[str]:
    return {m.split("/", 1)[0].lower() for m in members if "/" in m} - _SAYS_NOTHING


def _same_layout(members: list[str], folders: list[str]) -> str | None:
    """Return the highest folder of the game that has the same folders in it as the mod file."""
    wanted = _tops(members)
    inside: dict[str, set[str]] = {}
    for path in folders:
        parent, _, leaf = path.rpartition("/")
        inside.setdefault(parent, set()).add(leaf.lower())
    fitting = [f for f, has in inside.items() if wanted and wanted <= has and f.count("/") < 3]
    return min(fitting, key=lambda f: (f.count("/") + bool(f), f.lower()), default=None)


def _where_the_loader_goes(loader: dict[str, Any], members: list[str]) -> tuple[str, bool] | None:
    """Return the folder for a loader's own download, and whether its outer folder is kept. None for any other file."""
    wrapper = wrapper_of(members)
    for inner, own in ((members, bool(wrapper)), ([m.split("/", 1)[1] for m in members] if wrapper else [], False)):
        for name in loader["files"]:
            above, _, leaf = name.rpartition("/")
            if "*" not in name and any(m.lower() == leaf.lower() or m.lower().startswith(leaf.lower() + "/") for m in inner):
                return above, own
            if above and any(f"{m.lower()}/".startswith(f"{name.lower()}/") for m in inner):
                return "", own
    return None


def _way_in(place: dict[str, Any], members: list[str], name: str) -> tuple[int, str, bool] | None:
    """Say whether a mod belongs in one of the game's known folders: how sure that is, the folder, and whether the mod's
    outer folder is kept. None when it does not look like it."""
    folder, own = place["folder"], place["own_folder"]
    tops, endings = {t.lower() for t in place["tops"]}, tuple(place["endings"])
    wrapper = wrapper_of(members)
    if tops & _tops(members):  # "textures/...", so nothing is around it
        if not own:
            return 2, folder, True
        return (2, posixpath.join(folder, name), True) if wrapper else (2, folder, True)
    if wrapper and tops & _tops([m.split("/", 1)[1] for m in members]):
        return 2, folder, own
    if endings and any(m.lower().endswith(endings) for m in members):
        return 1, folder, own
    if tops or endings:
        return None
    # A file can hold several mods, each in its own folder already. Then nothing is put around them.
    loose = any("/" not in m and not m.lower().endswith((".txt", ".md", ".pdf", ".png", ".jpg", ".url")) for m in members)
    return 1, folder, bool(wrapper) or (own and loose)


def suggest(look: dict[str, Any], members: list[str], *, game_name: str, steam_id: str = "", name: str = "Mod") -> list[dict[str, Any]]:
    """Return the folders that make sense for this mod, the likeliest first, each with its reason in plain words."""
    folders = [str(f) for f in look.get("folders") or []]
    marks = {str(k): str(v) for k, v in (look.get("marks") or {}).items()}
    there = {f.lower(): f for f in folders}
    low = [m.lower() for m in members]
    wrapper = wrapper_of(members)
    found: list[dict[str, Any]] = []

    def add(folder: str, why: str, own_folder: bool) -> None:
        folder = there.get(folder.lower(), folder)
        if wrapper and wrapper.lower() == posixpath.basename(folder).lower():
            own_folder = False  # else it would end up in Mods/Mods
        if all(f["folder"].lower() != folder.lower() for f in found):
            found.append({"folder": folder, "why": why, "own_folder": own_folder, "exists": not folder or folder.lower() in there})

    def has(*endings: str) -> bool:
        return any(m.endswith(endings) for m in low)

    rules = rules_for(game_name, steam_id)
    places = rules["places"] if rules and rules["copying_works"] else []
    checked = [] if rules and rules["source"] == "mod-organizer" else places
    if rules and rules["loader"]:
        goes = None if rules["loader"].get("by_hand") else _where_the_loader_goes(rules["loader"], members)
        if goes:
            add(goes[0], f"This is {rules['loader']['name']} itself, and it belongs here.", goes[1])
    for inner, own in ((members, bool(wrapper)), ([m.split("/", 1)[1] for m in members] if wrapper else [], False)):
        # The mod file can have the game's folder in it already. Then it goes one step above.
        begins = next((p["folder"] for p in checked if p["folder"] and any(m.lower().startswith(p["folder"].lower() + "/") for m in inner)), "")
        if begins:
            add("", f"The mod file already has the folder {begins} in it, so it goes here.", own)
            break
    ways = [(way, p) for p in checked if (way := _way_in(p, members, name))]
    # Of two that fit equally, one in a part of the game that is not installed, such as an add-on, comes last.
    for (_sure, folder, own), place in sorted(ways, key=lambda w: (-w[0][0], bool(folders) and w[0][1].split("/", 1)[0].lower() not in there)):
        add(folder, f"Mods for {game_name} usually go here.{' It is for ' + place['what'] + '.' if place['what'] else ''}", own)
    for used in (look.get("used") or [])[:1]:
        add(str(used), "You used this folder for this game before.", bool(wrapper))
    for inner, own in ((members, True), ([m.split("/", 1)[1] for m in members] if wrapper else [], False)):
        fits = _same_layout(inner, folders)
        if fits is not None:
            names = " and ".join(sorted({m.split("/", 1)[0] for m in inner if m.split("/", 1)[0].lower() in _tops(inner)})[:2])
            add(fits, f"The mod holds {names}, and the game has the same here.", own and bool(wrapper))
            break
    above = {k: posixpath.dirname(v) for k, v in marks.items()}
    if "bepinex" in marks and has(".dll"):
        add(f"{marks['bepinex']}/plugins", "BepInEx is installed, and it loads mods from here.", True)
    if "melonloader" in marks and has(".dll"):
        add(posixpath.join(above["melonloader"], "Mods"), "MelonLoader is installed, and it loads mods from here.", False)
    if "reframework" in marks and has(".lua", ".dll"):
        kind = "autorun" if has(".lua") else "plugins"
        add(f"{marks['reframework']}/{kind}", "REFramework is installed, and it loads this kind of mod from here.", False)
    if "ue4ss" in marks and has("main.lua", "main.dll"):
        add(posixpath.join(marks["ue4ss"], "Mods"), "UE4SS is installed, and it loads mods from here.", True)
    if "paks" in marks and has(".pak", ".ucas", ".utoc"):
        add(f"{marks['paks']}/~mods", "Unreal games usually load extra .pak files from here.", False)
    for place in places if not checked else []:
        add(place["folder"], f"Mod Organizer, another mod manager, uses this folder for {game_name}.", bool(wrapper))
    for path in folders:
        if posixpath.basename(path).lower() in _MODS_FOLDERS and path.count("/") < 3:
            add(path, "The name suggests that this folder is for mods.", True)
    return found[:4]


def notes_for(look: dict[str, Any], members: list[str], *, game_name: str, steam_id: str = "") -> list[str]:
    """Return what the person should know before adding this mod, whatever the folder."""
    marks = look.get("marks") or {}
    low = [m.lower() for m in members]
    notes = []
    rules = rules_for(game_name, steam_id)
    if rules and rules["online"]:
        notes.append(rules["online"])
    if rules and not rules["copying_works"]:
        tool = rules["tool"]["name"] or "a mod tool of its own"
        notes.append(f"Most mods for this game need {tool}. Copying their files is not enough, so add this one here only if its page says to copy it.")
    elif rules and rules["outside"]:
        notes.append(f"Many mods for this game go somewhere else: {rules['outside']}. This app only adds mods inside the game's folder.")
    programs = sorted({posixpath.basename(m) for m in members if m.lower().endswith(_PROGRAMS)})
    if programs:
        more = f" and {len(programs) - 1} more" if len(programs) > 1 else ""
        notes.append(f"This mod contains program files ({programs[0]}{more}). They can do anything on the handheld, so add it only if you trust where it comes from.")
    for mark, name, needs in (
        ("bepinex", "BepInEx", any("bepinex/plugins/" in f"/{m}" for m in low)),
        ("ue4ss", "UE4SS", any(m.endswith("scripts/main.lua") for m in low)),
    ):
        if needs and mark not in marks and not any(m.endswith((f"{mark}.dll", "bepinex/core/bepinex.dll")) for m in low):
            notes.append(f"This looks like a mod for {name}, and {name} is not in this game's folder. The mod does nothing without it.")
    if "unity" in marks and any(m.endswith(".dll") for m in low) and not notes[1:] and not {"bepinex", "melonloader"} & set(marks):
        notes.append("This game is made with Unity. There, .dll mods usually need a loader first, such as BepInEx or MelonLoader, and none is in this game's folder.")
    if "ue4ss" in marks and any(m.endswith("scripts/main.lua") for m in low) and not any(m.endswith("enabled.txt") for m in low):
        notes.append("UE4SS may also want this mod's name in its mods.txt. The mod's own page says so if it does.")
    return notes


def is_known_for_anti_cheat(steam_id: str) -> bool:
    """Tell whether a game is on the list of games with anti-cheat. Not being there never means that it is safe."""
    return steam_id in ANTI_CHEAT_STEAM_IDS


def look(transport: HandheldTransport, game_dir: str, *, timeout: int = 40) -> dict[str, Any]:
    """Read the game's folders on the handheld. A game with anti-cheat, or one that could not be checked, is refused."""
    answer = parse_remote_json_result(
        transport.run_python(script(_LOOK, game=game_dir), timeout=timeout), "The game's folder could not be read.", require_ok=True
    )
    if answer.get("anti_cheat") == "found":
        raise SafetyViolationError(
            "Anti-cheat protection was found in this game's folder. Ally Companion does not change it, because mods could get your account banned."
        )
    if answer.get("anti_cheat") != "none":
        raise SafetyViolationError("Could not check this game for anti-cheat protection, so nothing was changed. Try again.")
    return answer


def check(transport: HandheldTransport, game_dir: str, name: str, files: list[str], *, timeout: int = 30) -> dict[str, Any]:
    """Say which of the game's files would be replaced. Changes nothing."""
    return parse_remote_json_result(
        transport.run_python(script(_CHECK, game=game_dir, name=name, files=files), timeout=timeout),
        "The game's folder could not be read.", require_ok=True,
    )


# --- Adding one --------------------------------------------------------------------------------------------------


def _read_mod(archive: Path, selections: dict[str, Any] | None, max_bytes: int) -> tuple[dict[str, Any], dict[str, Any] | None, list[tuple[str, str]]]:
    """Return what is in the mod file, its own questions if it has any, and each file with its name inside the mod."""
    summary = inspect_mod_archive(archive, max_bytes=max_bytes)
    members = [m for m in summary["members"] if not _is_archive_clutter_member(m)]
    questions = None
    pairs = [(m, m) for m in members]
    if summary.get("has_fomod"):
        text = read_fomod_xml_from_archive(archive, max_bytes=max_bytes)
        questions = parse_fomod_xml(text)
        pairs = [(src, dst) for src, dst in plan_fomod_install(text, members, selections=selections) if not _is_archive_clutter_member(dst)]
    if not pairs:
        raise SafetyViolationError("There is nothing to install in this mod file.")
    return summary, questions, pairs


# What Preview Mode shows, where there is no handheld to look at.
SAMPLE_GAME = {
    "folders": ["Engine", "Game", "Game/Binaries", "Game/Binaries/Win64", "Game/Content", "Game/Content/Movies", "Game/Content/Paks"],
    "all": True, "marks": {"paks": "Game/Content/Paks"}, "used": [],
}


def choose_place(
    transport: HandheldTransport | None, archive: str | Path, *, game_id: str = "", game_name: str, install_dir: str,
    fomod_selections: dict[str, Any] | None = None, max_bytes: int = MAX_UNCOMPRESSED_BYTES,
) -> dict[str, Any]:
    """Look at the mod and at the game, and say which folders make sense. Changes nothing. No transport is Preview Mode."""
    archive = Path(archive)
    _refuse_protected(game_name, install_dir)
    summary, questions, pairs = _read_mod(archive, fomod_selections, max_bytes)
    members = [dst for _src, dst in pairs]
    around = look(transport, _game_folder(install_dir)) if transport else SAMPLE_GAME
    steam_id = game_id if game_id.isdigit() else ""
    name = mod_name_of(archive.name)
    rules = rules_for(game_name, steam_id)
    return {
        "dry_run": True, "choose_folder": True, "archive": archive.name, "mod_name": name, "game_name": game_name,
        "has_fomod": bool(summary["has_fomod"]), "fomod": questions, "file_count": len(pairs), "total_bytes": int(summary["total_bytes"]),
        "own_folder_name": wrapper_of(members) or name,
        "suggestions": suggest(around, members, game_name=game_name, steam_id=steam_id, name=name),
        "folders": around["folders"], "all_folders": bool(around["all"]),
        "notes": notes_for(around, members, game_name=game_name, steam_id=steam_id),
        "known_anti_cheat": is_known_for_anti_cheat(steam_id), "has_rules": bool(rules and rules["copying_works"] and rules["places"]),
    }


def _refuse_protected(game_name: str, install_dir: str) -> None:
    if is_anti_cheat_protected(game_name, install_dir):
        raise SafetyViolationError(f"{game_name} uses online anti-cheat protection. Ally Companion locks modding for this game.")


def place_mod(
    transport: HandheldTransport | None, archive: str | Path, *, game_id: str = "", game_name: str, install_dir: str,
    folder: str, own_folder: bool | None = None, fomod_selections: dict[str, Any] | None = None, dry_run: bool = True,
    accept_anti_cheat: bool = False,
    preferred_data_root: str = "", max_bytes: int = MAX_UNCOMPRESSED_BYTES, chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
) -> dict[str, Any]:
    """Show what adding this mod to a folder of the game would do, or add it. No transport is Preview Mode."""
    archive = Path(archive)
    _refuse_protected(game_name, install_dir)
    if is_known_for_anti_cheat(game_id) and not (dry_run or accept_anti_cheat):
        raise SafetyViolationError(f"{game_name} is known to use anti-cheat protection, and mods can get your account banned. Nothing was changed.")
    game = _game_folder(install_dir)
    target = clean_folder(folder)
    summary, _questions, pairs = _read_mod(archive, fomod_selections, max_bytes)
    name = mod_name_of(archive.name)
    ends = end_places([dst for _src, dst in pairs], name=name, folder=target, own_folder=own_folder)
    if len({e.lower() for e in ends}) != len(ends):
        raise SafetyViolationError("This mod holds the same file twice, so the app can't add it.")
    answer = {
        "dry_run": dry_run, "ok": True, "game_id": game_id, "game_name": game_name, "adapter": "generic", "mod_name": name,
        "folder": target, "target_mod_dir": _join_remote_path(game, *target.split("/")) if target else game,
        "file_count": len(ends), "total_bytes": int(summary["total_bytes"]),
    }
    before = check(transport, game, name, ends) if transport else {"taken_by": "", "replaced": [], "updates": False}
    if before["taken_by"]:
        raise SafetyViolationError(f"{before['taken_by']} uses some of the same files. Turn it off or remove it first.")
    if dry_run:
        return {**answer, "planned_files": ends, "replaced_files": before["replaced"], "updates": bool(before["updates"])}
    if transport is None:
        return {**answer, "installed_files": len(ends)}

    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        raise SafetyViolationError("Could not resolve a safe backup folder on the handheld.")
    upload = _join_remote_path(_validate_remote_target_allow_posix(env.backup_root), ".ally_staging", f"mod_{secrets.token_hex(6)}.zip")
    # Allows about 2 MB/s plus time per file, which slow microSD cards and virus scanning can need.
    timeout = 300 + answer["total_bytes"] // (2 * 1024 * 1024) + len(ends) // 10
    with tempfile.TemporaryDirectory() as tmp:
        packed = Path(tmp) / "mod.zip"
        repack(archive, list(zip([src for src, _dst in pairs], ends, strict=True)), packed, max_bytes=max_bytes, timeout=timeout)
        transport.upload_file(packed, upload, chunk_size=chunk_size)
    done = _run_mod_change(
        transport,
        script(_ADD, game=game, name=name, folder=target, upload=upload, game_name=game_name,
               backups=_join_remote_path(env.backup_root, "ModBackups")),
        operation="mods.install", action="mod installation", error_default="The mod could not be added.", timeout=timeout,
    )
    return {
        **answer, "installed_files": json_int(done.get("installed_files"), "installed file count"),
        "backup_id": str(done.get("backup_id") or ""), "warnings": changed_note(done),
    }


def changed_note(done: dict[str, Any]) -> list[str]:
    """Say which files the game or someone else changed since the mod was turned on."""
    stays, goes = ([str(c[1]) for c in done.get("changed") or [] if c[0] == what] for what in ("stays", "goes"))
    notes = []
    if stays:
        files = "1 file" if len(stays) == 1 else f"{len(stays)} files"
        notes.append(f"{files} changed since this mod was turned on, by a game update or by you, so the newer version was left in place: {stays[0]}")
    if goes:
        notes.append(f"Settings changed since this mod was turned on. They are in the mod's backup: {goes[0]}")
    return notes
