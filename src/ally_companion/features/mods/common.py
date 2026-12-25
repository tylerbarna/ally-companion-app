"""What every way of changing mods shares: checked folders, repacked mod files, and moves that can be taken back."""

from __future__ import annotations

import os
import posixpath
import re
import tempfile
import unicodedata
import zipfile
from pathlib import Path
from typing import Any

from ...device_lock import device_operation
from ...safety import (
    SafetyViolationError,
    assert_remote_answer,
    assert_safe_archive_member,
    assert_safe_windows_target,
    parse_remote_json_result,
)
from ...safety import (
    _is_link_or_reparse_point as _is_link_or_junction,
)
from ...safety import (
    join_remote_target_path as _join_remote_path,
)
from ...transport.base import HandheldTransport
from .archive import extract_mod_archive_to_staging


def _validate_remote_target_allow_posix(raw_path: str) -> str:
    return assert_safe_windows_target(raw_path)


def _with_xbox_content(folder: str) -> str:
    """The Xbox app keeps a game's program one folder further in, and mods only work beside the program."""
    is_xbox = re.search(r"[\\/]XboxGames[\\/][^\\/]+[\\/]?$", folder, re.IGNORECASE)
    return _join_remote_path(folder, "Content") if is_xbox else folder


def _game_folder(install_dir: str) -> str:
    """Return the folder with the game's program, checked for safety."""
    return _with_xbox_content(_validate_remote_target_allow_posix(install_dir))


def _is_archive_clutter_member(member_path: str) -> bool:
    raw = (member_path or "").replace("\\", "/").strip().strip("/")
    if not raw:
        return True
    base = posixpath.basename(raw)
    low = raw.lower()
    return (
        low == "__macosx"
        or low.startswith("__macosx/")
        or "/__macosx/" in low
        or base.lower() in (".ds_store", "thumbs.db")
        or base.startswith("._")
    )


def _walk_regular_files(root_dir: Path) -> list[Path]:
    """Collect regular non-symlink, non-junction files under root_dir."""
    found: list[Path] = []
    try:
        if _is_link_or_junction(root_dir) or not root_dir.is_dir():
            return found
    except OSError:
        return found
    try:
        walker = os.walk(root_dir, onerror=lambda _e: None)
    except OSError:
        return found
    for dirpath, dirnames, filenames in walker:
        kept_dirs: list[str] = []
        for dname in dirnames:
            dp = Path(dirpath) / dname
            try:
                if not _is_link_or_junction(dp):
                    kept_dirs.append(dname)
            except OSError:
                continue
        dirnames[:] = kept_dirs
        for fname in sorted(filenames):
            fp = Path(dirpath) / fname
            try:
                if not _is_link_or_junction(fp) and fp.is_file():
                    found.append(fp)
            except OSError:
                continue
    return found


def repack(archive: Path, pairs: list[tuple[str, str]], target: Path, *, max_bytes: int, timeout: int) -> None:
    """Write a new .zip that holds each chosen file of a mod under the name it gets on the handheld."""
    with tempfile.TemporaryDirectory() as tmp:
        raw = Path(tmp) / "raw"
        extract_mod_archive_to_staging(archive, raw, max_bytes=max_bytes, timeout=timeout)
        raw = raw.resolve()
        there = {fp.relative_to(raw).as_posix().lower(): fp for fp in _walk_regular_files(raw)}
        total = 0
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for member, wanted in pairs:
                file = there.get(assert_safe_archive_member(member).lower())
                if file is None or not file.is_file():
                    raise SafetyViolationError("The mod file could not be read completely. Download it again.")
                total += file.stat().st_size
                if total > max_bytes:
                    raise SafetyViolationError("This mod is larger than 2 GiB when unpacked, which is more than this app installs.")
                zf.write(file, arcname=assert_safe_archive_member(wanted))


# Changes to large mods on microSD take a while; a lost connection is detected separately by the SSH keepalive.
MOD_CHANGE_TIMEOUT_SECONDS = 1800

# Runs on the handheld after REMOTE_WIN_LONG_PATH_PREAMBLE.
REMOTE_MOD_STATE_SNIPPET = r"""
import errno, json, os, posixpath, re, shutil, stat, sys

def _path_key(p):
    return os.path.normcase(os.path.abspath(p))

def _write_json_atomic(path, payload):
    tmp = _safe_temp_sibling(path, f".{os.getpid()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(payload, indent=2) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)

def _list_tree_strict(root):
    # Every regular file under root. An unreadable folder raises, so nothing is deleted without a backup.
    def on_err(err):
        raise RuntimeError(f"Could not read {getattr(err, 'filename', '') or root}, so nothing was changed: {err}")
    out = []
    for r, dnames, fnames in os.walk(root, onerror=on_err):
        dnames[:] = sorted(d for d in dnames if not _safe_islink(os.path.join(r, d)))
        for fn in sorted(fnames):
            fp = os.path.join(r, fn)
            if not _safe_islink(fp):
                out.append(fp)
    return out

def _force_unlink(fp):
    # Unlinking never touches the data of other hard links to the same file.
    try:
        os.unlink(fp)
    except PermissionError:
        os.chmod(fp, stat.S_IWRITE | stat.S_IRUSR)
        os.unlink(fp)

def _remove_empty_dirs(root):
    if not root or not os.path.isdir(root) or _safe_islink(root):
        return
    for r, _dn, _fn in os.walk(root, topdown=False, onerror=lambda _e: None):
        try:
            if not _safe_islink(r):
                os.rmdir(r)
        except OSError:
            pass

def _is_cross_volume(exc):
    return getattr(exc, "errno", None) == errno.EXDEV or getattr(exc, "winerror", None) == 17

def _move_item(src, dst):
    # A rename either happens completely or not at all; only a move to another drive needs a copy.
    try:
        os.rename(src, dst)
        return
    except OSError as exc:
        if not _is_cross_volume(exc):
            raise
    tmp = _safe_temp_sibling(dst, f".ally_move.{os.getpid()}.tmp")
    try:
        if os.path.isdir(src):
            shutil.copytree(src, tmp, symlinks=True)
        else:
            shutil.copy2(src, tmp)
        os.rename(tmp, dst)
    except BaseException:
        if os.path.isdir(tmp):
            shutil.rmtree(tmp, ignore_errors=True)
        elif os.path.lexists(tmp):
            _force_unlink(tmp)
        raise
    if os.path.isdir(src):
        shutil.rmtree(src)
    else:
        _force_unlink(src)

def _toggle_tracked_mod(t_fp, t_meta, pairs, enable, journal, asides):
    # pairs is [(live path, disabled path)]. Also finishes a toggle that was interrupted partway.
    wanted = [(d, l) if enable else (l, d) for l, d in pairs]
    moves = [(a, b) for a, b in wanted if os.path.isfile(a) and not _safe_islink(a)]
    if not moves and not any(os.path.isfile(b) for _a, b in wanted):
        raise RuntimeError(f"{'Disabled' if enable else 'Active'} mod files not found: {t_meta.get('mod_name')}")
    for src, dst in moves:
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if _safe_islink(dst) or os.path.isdir(dst):
            raise RuntimeError(f"A folder or link is in the way of a mod file: {dst}")
        if os.path.lexists(dst):
            aside = _safe_temp_sibling(dst, f".ally_aside.{os.getpid()}.tmp")
            os.rename(dst, aside)
            journal.append(("move", dst, aside))
            asides.append(aside)
        _move_item(src, dst)
        journal.append(("move", src, dst))
    journal.append(("meta", t_fp, dict(t_meta)))
    t_meta["enabled"] = bool(enable)
    _write_json_atomic(t_fp, t_meta)

def _undo_journal(journal):
    # Returns what could not be put back. Steps marked "in order" depend on each other: after one of them is stuck, the
    # earlier ones stay as they are too. See placed.py.
    failed, stuck = [], False
    for step in reversed(journal):
        in_order = len(step) > 3
        if in_order and stuck:
            continue
        try:
            if step[0] == "move":
                src, dst = step[1:3]
                if os.path.lexists(src):
                    raise OSError(f"{src} already exists")
                os.makedirs(os.path.dirname(src), exist_ok=True)
                _move_item(dst, src)
            else:
                _write_json_atomic(step[1], step[2])
        except OSError as exc:
            failed.append(f"{step[1]} ({exc})")
            stuck = stuck or (in_order and step[0] == "move")
    return failed

def _undo_note(failed):
    if not failed:
        return "Everything was put back as it was."
    return f"{len(failed)} item(s) could not be put back: " + "; ".join(failed[:5])
"""


def _run_mod_change(
    transport: HandheldTransport,
    script: str,
    *,
    operation: str,
    action: str,
    error_default: str,
    timeout: int,
) -> dict[str, Any]:
    """Run one changing script while holding the handheld-side lease, and explain a lost answer."""
    with device_operation(transport, operation):
        res = transport.run_python(script, timeout=timeout)
    assert_remote_answer(
        res,
        action,
        "Check the mod list and the newest entry in the mod backups before trying again.",
    )
    return parse_remote_json_result(res, error_default, require_ok=True)


def plain_name(name: str) -> str:
    """Return a game's name for comparing: only its letters and digits, without accents."""
    return "".join(c for c in unicodedata.normalize("NFKD", re.sub("[\u2122\u00ae\u00a9]", "", name)).lower() if c.isalnum())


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
    # Windows can have a short name such as ALLY_C~1 for the same folder.
    if any(p == ".ally_companion_mods" or re.search(r"~\d+(\.|$)", p) for p in clean.lower().split("/")):
        raise SafetyViolationError("This folder belongs to Ally Companion. Choose another one.")
    return clean
