"""The files behind automatic save backups: make a dated copy of one game, list these copies, remove old ones.

Saves are only ever opened for reading here. ``_remove_one`` in ``_COPIES_SNIPPET`` is the only code that deletes. It takes
the name of a copy, never a path, and works through the copy's own list of files, so a file that is not on that list
stops it. The same code runs on the handheld and on this computer.
"""

from __future__ import annotations

import contextlib
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..discovery.paths import discover_environment
from ..safety import REMOTE_WIN_LONG_PATH_PREAMBLE, SafetyViolationError, parse_remote_json_result
from ..transport.base import HandheldTransport
from .emudeck import SAVE_BACKUP_TIMEOUT_SECONDS
from .save_picker import copy_code, whole_game
from .saves import _saves_backup_dir

PREFIX = "Auto"
MADE_BY = "ally-companion-automatic"
FORMAT = 1
REASONS = ("schedule", "mods")

_COPIES_SNIPPET = r"""
import hashlib, json, os, re, secrets, stat, time

MADE_BY, FORMAT, REASONS = "ally-companion-automatic", 1, ("schedule", "mods")
MANIFEST, GOING = "snapshot_manifest.json", ".ally-deleting-"
NAME = re.compile(r"Auto_[0-9]{8}_[0-9]{6}(_[0-9]{1,4})?")
HALF_WRITTEN = re.compile(re.escape(MANIFEST) + r"\.[0-9a-f]{8}\.new")  # left when keeping a copy was cut off
_BAD = (KeyError, TypeError, ValueError, AttributeError, OverflowError, RecursionError)

class Leave(Exception):
    pass

def _is_link(path):
    st = os.lstat(path)
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)

def _real(path):
    return os.path.normcase(os.path.realpath(path))

def _inside(path, folder):
    return path == folder or path.startswith(folder.rstrip("\\/") + os.sep)

def _manifest(folder, name):
    # What a copy says about itself. Anything unusual means that it is not ours to touch.
    path = os.path.join(folder, MANIFEST)
    if _is_link(folder) or not os.path.isdir(folder) or not os.path.lexists(path) or _is_link(path):
        raise Leave("it is not a whole automatic backup")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, ValueError, RecursionError):
        raise Leave("its list of files cannot be read")
    if not isinstance(meta, dict) or meta.get("made_by") != MADE_BY or meta.get("kind") != "automatic":
        raise Leave("the automatic backup did not make it")
    if meta.get("format") != FORMAT:
        raise Leave("a newer version of Ally Companion made it")
    if meta.get("snapshot_id") != name or meta.get("reason") not in REASONS:
        raise Leave("its name does not fit what is in it")
    if not isinstance(meta.get("game"), str) or not meta["game"] or not isinstance(meta.get("at"), int):
        raise Leave("it does not say which game it is for, or when it was made")
    return meta

def _listed(meta):
    # Relative path of every file in the copy, with its size.
    files = {}
    folders = meta.get("folders")
    if not isinstance(folders, list) or not folders:
        raise Leave("its list of files is empty")
    for folder in folders:
        try:
            key, items = folder["folder_key"], folder["files"]
            for item in items:
                parts = [key, *item["rel_path"].split("/")]
                if any(p in ("", ".", "..") or re.search(r'[\\/:\x00]', p) for p in parts):
                    raise Leave("its list of files is damaged")
                files[os.path.normcase(os.path.join(*parts))] = int(item["bytes"])
        except _BAD:
            raise Leave("its list of files is damaged")
    return files

def _whole(folder, meta):
    try:
        return not meta.get("skipped_files") and all(
            os.path.getsize(os.path.join(folder, rel)) == size for rel, size in _listed(meta).items()
        )
    except (OSError, Leave):
        return False

def _undamaged(folder, meta):
    # The sizes alone do not show that a power cut left only zeros in the files.
    try:
        for part in meta["folders"]:
            for item in part["files"]:
                h = hashlib.sha256()
                with open(os.path.join(folder, part["folder_key"], *item["rel_path"].split("/")), "rb") as fh:
                    for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                        h.update(chunk)
                if h.hexdigest() != item["sha256"]:
                    return False
        return True
    except (OSError, *_BAD):
        return False

def read_copies(backup_dir):
    copies, left_alone = [], []
    for name in sorted(os.listdir(backup_dir)) if os.path.isdir(backup_dir) else []:
        if not NAME.fullmatch(name):
            continue
        folder = os.path.join(backup_dir, name)
        try:
            meta = _manifest(folder, name)
            until = meta.get("keep_until")
            copies.append({
                "snapshot_id": name, "game": meta["game"], "at": meta["at"], "bytes": sum(_listed(meta).values()), "files": len(_listed(meta)),
                "reason": meta["reason"], "keep_until": until if isinstance(until, int) else None,
                "forever": meta.get("forever") is not False or not (until is None or isinstance(until, int)),
                "complete": _whole(folder, meta), "mods": meta.get("mods"), "mark": str(meta.get("mark") or ""),
            })
        except Leave as why:
            left_alone.append({"snapshot_id": name, "why": str(why)})
        except (OSError, *_BAD) as exc:
            left_alone.append({"snapshot_id": name, "why": str(exc)})
    return copies, left_alone

def _check_place(backup_dir, never):
    if not never:
        raise Leave("it is not known where your saves are")
    if not os.path.isabs(backup_dir) or not os.path.isdir(backup_dir) or _is_link(backup_dir):
        raise Leave("the backup folder is not a normal folder")
    here = _real(backup_dir)
    for path in never:
        there = _real(path)
        if _inside(here, there) or _inside(there, here):
            raise Leave("the backup folder and a folder with saves or games lie in each other: " + path)
    return here

def _check_tree(folder, meta):
    # Every file has to be on the list, and nothing may lead out of the folder.
    listed, inside = _listed(meta), _real(folder)
    files, folders = [], []
    def stop(err):
        raise err
    for where, dirs, names in os.walk(folder, onerror=stop):
        for d in dirs:
            path = os.path.join(where, d)
            if _is_link(path) or not _inside(_real(path), inside):
                raise Leave("there is a link in it")
            folders.append(path)
        for n in names:
            path = os.path.join(where, n)
            rel = os.path.normcase(os.path.relpath(path, folder))
            st = os.lstat(path)
            if _is_link(path) or not stat.S_ISREG(st.st_mode) or st.st_nlink > 1:
                raise Leave("there is a link in it")
            if rel == MANIFEST:
                continue
            if HALF_WRITTEN.fullmatch(rel):
                files.append(path)
                continue
            if rel not in listed:
                raise Leave("there is a file in it that the backup did not put there")
            if st.st_size != listed[rel]:
                raise Leave("a file in it is not the one that the backup put there")
            files.append(path)
    return files, folders

def _remove_one(backup_dir, name, never, going_too, proven):
    # The only place in the automatic backup that deletes.
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise Leave("this is not the name of an automatic backup")
    here = _check_place(backup_dir, never)
    folder, going = os.path.join(backup_dir, name), os.path.join(backup_dir, GOING + name)
    cut_off = not os.path.lexists(folder) and os.path.lexists(going)
    now = going if cut_off else folder
    if not os.path.lexists(now):
        return
    if _is_link(now) or os.path.dirname(_real(now)) != here:
        raise Leave("it does not lie in the backup folder")
    if cut_off and not os.listdir(now):
        os.rmdir(now)
        return
    meta = _manifest(now, name)
    if meta.get("forever") is not False:
        raise Leave("it is kept forever")
    until = meta.get("keep_until")
    if until is not None and not (isinstance(until, int) and until <= time.time()):
        raise Leave("it is kept until a later day")
    _listed(meta)  # before anything in the list is used
    for source in meta["folders"]:
        there = _real(str(source.get("source_path") or backup_dir))
        if _inside(there, here) or _inside(here, there):
            raise Leave("it lies in the same place as the saves it was made from")
    if not cut_off:
        whole = _whole(now, meta)
        for c in read_copies(backup_dir)[0]:
            other = c["snapshot_id"]
            if c["game"] != meta["game"] or c["at"] < meta["at"] or other == name or other in going_too:
                continue
            if not c["complete"] and (whole or c["files"] < len(_listed(meta))):
                continue  # one that lacks a file only replaces another one like that, and only if it holds as much
            if other not in proven:
                there = os.path.join(backup_dir, other)
                proven[other] = _undamaged(there, _manifest(there, other))
            if proven[other]:
                break
        else:
            raise Leave("it is the newest good backup of this game")
    _check_tree(now, meta)
    if not cut_off:
        if os.path.lexists(going):
            raise Leave("an earlier try left something with the same name")
        os.rename(folder, going)  # first, because half of a backup must never look like a whole one
    try:
        files, folders = _check_tree(going, meta)
    except Leave:
        if not cut_off:
            os.rename(going, folder)  # something was put into it meanwhile, so it gets its name back
        raise
    inside = _real(going)
    def remove_file(path):
        if _is_link(path) or not _inside(_real(os.path.dirname(path)), inside):
            raise Leave("something in it was changed meanwhile")
        os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
        os.remove(path)
    for path in files:
        remove_file(path)
    for sub in sorted(folders, key=len, reverse=True):
        os.rmdir(sub)
    remove_file(os.path.join(going, MANIFEST))  # last, so that a cut can be recognized and finished later
    os.rmdir(going)

def keep_copy(backup_dir, name, forever):
    # Only changes what the copy says about itself.
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise Leave("this is not the name of an automatic backup")
    folder = os.path.join(backup_dir, name)
    meta = _manifest(folder, name)
    path = os.path.join(folder, MANIFEST)
    tmp = f"{path}.{secrets.token_hex(4)}.new"
    with open(tmp, "x", encoding="utf-8", newline="\n") as fh:  # never a file that is already there
        fh.write(json.dumps({**meta, "forever": bool(forever), "keep_until": None if forever else meta.get("keep_until")}, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)

def remove_copies(backup_dir, names, never):
    removed, left_alone, proven = [], [], {}
    unfinished = [n[len(GOING):] for n in os.listdir(backup_dir) if n.startswith(GOING) and NAME.fullmatch(n[len(GOING):])]
    for name in [*unfinished, *names]:
        try:
            _remove_one(backup_dir, name, never, set(names), proven)
            if name in names:
                removed.append(name)
        except Leave as why:
            left_alone.append({"snapshot_id": name, "why": str(why)})
        except (OSError, *_BAD) as exc:
            left_alone.append({"snapshot_id": name, "why": str(exc)})
    return removed, left_alone
"""


class CannotCopyError(SafetyViolationError):
    """This game can never be copied this way, so trying again later is no use."""


def _here() -> dict[str, Any]:
    """Return the same functions for the copies on this computer."""
    space: dict[str, Any] = {}
    exec(compile(_COPIES_SNIPPET, "automatic-copies", "exec"), space)  # noqa: S102  (our own fixed text above)
    return space


def _backup_dir(transport: HandheldTransport, preferred_data_root: str) -> str:
    folder = _saves_backup_dir(discover_environment(transport, preferred_data_root=preferred_data_root).backup_root)
    if not folder:
        raise SafetyViolationError("Could not find a safe backup folder.")
    return folder


def _ask(transport: HandheldTransport, code: str, timeout: int, problem: str, if_lost: str = "") -> dict[str, Any]:
    res = transport.run_python(
        _COPIES_SNIPPET + REMOTE_WIN_LONG_PATH_PREAMBLE + "\nenable_remote_win_long_paths()\n" + code, timeout=timeout
    )
    return parse_remote_json_result(res, problem, require_ok=True, **({"if_lost": if_lost} if if_lost else {}))


def save_folders(scan: dict[str, Any]) -> list[str]:
    """Return every folder that holds saves. Nothing may ever be deleted in, around or above one of them."""
    folders = set(scan.get("emulator_folders") or [])
    for game in scan.get("games") or []:
        for save in game.get("saves") or []:
            folders.add(save["folder"])
            folders.update(path.rsplit("/", 1)[0] for path in save.get("paths") or [])
    return sorted(f for f in folders if f)


def make_copy(
    transport: HandheldTransport,
    scan: dict[str, Any],
    game: str,
    *,
    reason: str = "schedule",
    keep_days: int | None = None,
    mods: list[dict[str, Any]] | None = None,
    mark: str = "",
    whole_only: bool = False,
    preferred_data_root: str = "",
    now: float | None = None,
) -> dict[str, Any]:
    """Copy all saves of one game into a new dated backup. ``keep_days``: None as long as there is room, 0 forever.

    With ``whole_only`` nothing stays if a file cannot be copied, because there is a backup without it already.
    """
    if reason not in REASONS:
        raise ValueError(f"Unknown reason: {reason}")
    folders = whole_game(scan, game)
    if not folders:
        raise CannotCopyError(
            f"{game} keeps its saves in the Windows registry, which automatic backups can't copy. Use Back Up for it."
        )
    [entry] = [g for g in scan["games"] if g["name"] == game]
    registry, links = bool(entry.get("registry")), list(entry.get("left_out") or [])
    at = int(time.time() if now is None else now)
    about = {
        "kind": "automatic", "made_by": MADE_BY, "format": FORMAT, "game": game, "at": at, "reason": reason,
        "keep_until": at + keep_days * 86400 if keep_days else None, "forever": keep_days == 0, "mods": mods,
        "mark": mark, **({"registry_left_out": True} if registry else {}), **({"links_left_out": links[:50]} if links else {}),
        "whole_only": whole_only,
    }
    res = transport.run_python(
        copy_code(_backup_dir(transport, preferred_data_root), folders, PREFIX, about), timeout=SAVE_BACKUP_TIMEOUT_SECONDS
    )
    out = parse_remote_json_result(
        res, f"The saves of {game} could not be backed up.", require_ok=True,
        if_lost="Your saves were only read. The backup may be missing, so it is made again next time.",
    )
    return {**out, "game": game, "at": at, "complete": not out.get("skipped_files"), "registry_left_out": registry, "links_left_out": links}


def list_copies(transport: HandheldTransport, *, preferred_data_root: str = "") -> dict[str, Any]:
    """List the automatic copies on the handheld, with its clock."""
    folder = _backup_dir(transport, preferred_data_root)
    return _ask(
        transport,
        f"copies, left = read_copies({folder!r})\n"
        'print(json.dumps({"ok": True, "copies": copies, "left_alone": left, "clock": time.time()}))\n',
        120, "The automatic backups could not be listed.",
    )


def remove_copies(
    transport: HandheldTransport, names: Iterable[str], *, never: Iterable[str], preferred_data_root: str = ""
) -> dict[str, Any]:
    """Remove old automatic copies from the handheld. ``never`` are all folders with saves and games."""
    folder = _backup_dir(transport, preferred_data_root)
    return _ask(
        transport,
        f"removed, left = remove_copies({folder!r}, {list(names)!r}, {list(never)!r})\n"
        'print(json.dumps({"ok": True, "removed": removed, "left_alone": left}))\n',
        1800, "Old backups could not be removed.", "Some old backups may already be gone. Your saves are never touched by this.",
    )


def keep_copy(transport: HandheldTransport, name: str, *, forever: bool, preferred_data_root: str = "") -> None:
    """Keep one automatic copy forever, or let it be removed like the others again."""
    folder = _backup_dir(transport, preferred_data_root)
    out = _ask(
        transport,
        f"try:\n    keep_copy({folder!r}, {name!r}, {forever!r})\n    why = ''\n"
        "except (Leave, OSError) as exc:\n    why = str(exc)\n"
        'print(json.dumps({"ok": True, "why": why}))\n',
        60, "The backup could not be changed.",
    )
    if out["why"]:
        raise SafetyViolationError(f"This backup was not changed: {out['why']}.")


def list_copies_here(folder: Path) -> dict[str, Any]:
    copies, left = _here()["read_copies"](str(folder))
    return {"ok": True, "copies": copies, "left_alone": left, "clock": time.time()}


def keep_copy_here(folder: Path, name: str, *, forever: bool) -> None:
    """Do the same with the copy on this computer, if there is one. Both lists stay alike, so they are not seen as different."""
    space = _here()
    with contextlib.suppress(OSError, space["Leave"]):
        space["keep_copy"](str(folder), name, forever)


def remove_copies_here(folder: Path, names: Iterable[str], *, never: Iterable[str]) -> dict[str, Any]:
    """Remove old automatic copies from this computer, with the same checks as on the handheld."""
    if not Path(folder).is_dir():
        return {"ok": True, "removed": [], "left_alone": []}
    removed, left = _here()["remove_copies"](str(folder), list(names), list(never))
    return {"ok": True, "removed": removed, "left_alone": left}


__all__ = [
    "CannotCopyError",
    "keep_copy",
    "keep_copy_here",
    "list_copies",
    "list_copies_here",
    "make_copy",
    "remove_copies",
    "remove_copies_here",
    "save_folders",
]
