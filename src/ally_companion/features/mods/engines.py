"""Safe mod inspection, installation with automatic backup, rollback, update guards, and profiles."""

from __future__ import annotations

import base64
import json
import os
import posixpath
import re
import secrets
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from ...device_lock import device_operation
from ...discovery.anti_cheat import ANTI_CHEAT_SCAN_REMOTE_PY
from ...discovery.paths import discover_environment
from ...safety import (
    MOD_ADAPTER_ALIASES,
    REMOTE_WIN_LONG_PATH_PREAMBLE,
    SafetyViolationError,
    assert_remote_answer,
    assert_safe_archive_member,
    assert_safe_steam_appid,
    assert_safe_windows_target,
    json_int,
    parse_remote_json_result,
    record_rollback_manifest,
    validate_single_folder_name,
    win_long_path,
)
from ...safety import (
    _is_link_or_reparse_point as _is_link_or_junction,
)
from ...safety import (
    join_remote_target_path as _join_remote_path,
)
from ...transport.base import DEFAULT_TRANSFER_CHUNK_SIZE, HandheldTransport
from .archive import (
    MAX_UNCOMPRESSED_BYTES,
    detect_single_mod_root_prefix,
    extract_mod_archive_to_staging,
    inspect_mod_archive,
    parse_fomod_xml,
    plan_fomod_install,
    read_fomod_xml_from_archive,
)
from .discovery import is_anti_cheat_protected

ADAPTER_LABELS = {
    "smapi": "Stardew Valley (SMAPI)",
    "cyberpunk": "Cyberpunk 2077 (RED4ext / ArchiveXL)",
    "balatro": "Balatro (Lovely)",
    "celeste": "Celeste (Everest)",
    "hollow-knight": "Hollow Knight (Lumafly)",
    "bg3": "Baldur's Gate 3 (.pak)",
    "bepinex": "Unity / BepInEx",
    "generic": "Standard Game Mod Folder",
}


def _lp_local(path: Path | str) -> str:
    raw = str(path)
    return win_long_path(raw) if os.name == "nt" else raw


def _detach_link_or_junction(path: Path | str) -> None:
    """Detach a file/directory symlink or Windows NTFS directory junction without entering its target."""
    raw = str(path)
    try:
        os.unlink(raw)
    except (PermissionError, IsADirectoryError, OSError):
        os.rmdir(raw)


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


def _break_hardlink_if_needed(path: Path) -> bool:
    """Unlink a hardlinked destination file (st_nlink > 1) so external staging trees stay unmodified."""
    try:
        if _is_link_or_junction(path) or not path.is_file():
            return False
        if os.stat(path).st_nlink <= 1:
            return False
    except OSError:
        return False
    try:
        os.unlink(path)
        return True
    except PermissionError:
        try:
            os.chmod(path, stat.S_IWRITE)
            os.unlink(path)
            return True
        except OSError as exc:
            raise SafetyViolationError(
                f"{path.name} also belongs to another folder, and could not be separated from it ({exc}). Close the game, then try again."
            ) from exc
    except OSError as exc:
        raise SafetyViolationError(
            f"{path.name} also belongs to another folder, and could not be separated from it ({exc}). Close the game, then try again."
        ) from exc


def _clear_ro_on_rmtree(func: Any, path: str, _exc_info: Any) -> None:
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def _validate_remote_target_allow_posix(raw_path: str) -> str:
    return assert_safe_windows_target(raw_path)


def _with_xbox_content(folder: str) -> str:
    """The Xbox app keeps a game's program one folder further in, and mods only work beside the program."""
    is_xbox = re.search(r"[\\/]XboxGames[\\/][^\\/]+[\\/]?$", folder, re.IGNORECASE)
    return _join_remote_path(folder, "Content") if is_xbox else folder


# Steam's Hollow Knight has the first folder; the Xbox app's and GOG's have the second.
HOLLOW_KNIGHT_DATA = ("hollow_knight_Data", "Hollow Knight_Data")


def _game_folder(install_dir: str) -> str:
    """Return the folder with the game's program, checked for safety."""
    return _with_xbox_content(_validate_remote_target_allow_posix(install_dir))


def _normalize_adapter_name(adapter: str) -> str:
    raw = (adapter or "generic").strip().lower() or "generic"
    return MOD_ADAPTER_ALIASES.get(raw, raw)


def resolve_mod_folder(
    install_dir: str,
    adapter: str,
    user_profile: str = "",
    appdata: str = "",
    localappdata: str = "",
    data_folder: str = "",
) -> str:
    """Resolve the mod target folder for a game and adapter, honoring AppData paths for BG3 and Balatro.

    ``data_folder`` is the one of ``HOLLOW_KNIGHT_DATA`` found on the handheld. Without it the store decides.
    """
    clean_install = _with_xbox_content((install_dir or "").strip())
    clean_adapter = _normalize_adapter_name(adapter)
    clean_up = (user_profile or "").strip()
    clean_app = (appdata or "").strip()
    clean_local = (localappdata or "").strip()

    if clean_adapter == "bg3":
        eff_local = clean_local or (_join_remote_path(clean_up, "AppData", "Local") if clean_up else "")
        if eff_local:
            return _join_remote_path(eff_local, "Larian Studios", "Baldur's Gate 3", "Mods")
        return _join_remote_path(clean_install, "Mods")

    if clean_adapter == "balatro":
        eff_app = clean_app or (_join_remote_path(clean_up, "AppData", "Roaming") if clean_up else "")
        if eff_app:
            return _join_remote_path(eff_app, "Balatro", "Mods")
        return _join_remote_path(clean_install, "Mods")

    if data_folder not in HOLLOW_KNIGHT_DATA:
        data_folder = HOLLOW_KNIGHT_DATA[clean_install != (install_dir or "").strip()]
    sub_mapping: dict[str, tuple[str, ...]] = {
        "smapi": ("Mods",),
        "bepinex": ("BepInEx", "plugins"),
        "cyberpunk": ("archive", "pc", "mod"),
        "celeste": ("Mods",),
        "hollow-knight": (data_folder, "Managed", "Mods"),
        "generic": ("Mods",),
    }
    parts = sub_mapping.get(clean_adapter, ("Mods",))
    return _join_remote_path(clean_install, *parts)


# Changes to large mods on microSD take a while; a lost connection is detected separately by the SSH keepalive.
MOD_CHANGE_TIMEOUT_SECONDS = 1800

# Runs on the handheld after REMOTE_WIN_LONG_PATH_PREAMBLE.
REMOTE_MOD_STATE_SNIPPET = r"""
import errno, json, os, posixpath, re, shutil, stat, sys

def _safe_islink(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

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
    # Returns what could not be put back.
    failed = []
    for step in reversed(journal):
        try:
            if step[0] == "move":
                _kind, src, dst = step
                if os.path.lexists(src):
                    raise OSError(f"{src} already exists")
                os.makedirs(os.path.dirname(src), exist_ok=True)
                _move_item(dst, src)
            else:
                _write_json_atomic(step[1], step[2])
        except OSError as exc:
            failed.append(f"{step[1]} ({exc})")
    return failed

def _undo_note(failed):
    if not failed:
        return "Everything was put back as it was."
    return f"{len(failed)} item(s) could not be put back: " + "; ".join(failed[:5])
"""

_REMOTE_MOD_PRELUDE = (
    "import os, posixpath, re, shutil, stat, sys\n"
    + REMOTE_WIN_LONG_PATH_PREAMBLE
    + "\nenable_remote_win_long_paths()\n"
    + REMOTE_MOD_STATE_SNIPPET
)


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


def _probe_remote_mod_context(
    transport: HandheldTransport,
    install_dir: str,
    adapter: str,
    *,
    timeout: int = 15,
    for_change: bool = False,
) -> tuple[str, bool]:
    """Resolve remote AppData-aware mod_dir and check install_dir for on-disk anti-cheat binaries.

    With ``for_change`` an incomplete anti-cheat check is an error, because modding a protected game can cost
    the user their account.
    """
    py = r"""
import json, os

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

install_dir = %s
%s
unread = []
has_ac = anti_cheat_in(install_dir, unread)
scan_error = unread[-1] if unread else ""

print(json.dumps({
    "has_anticheat": has_ac,
    "scan_error": scan_error,
    "appdata": os.environ.get("APPDATA", ""),
    "localappdata": os.environ.get("LOCALAPPDATA", ""),
    "data_folder": next((n for n in %s if _safe_isdir(os.path.join(install_dir, n))), ""),
}))
""" % (  # noqa: UP031
        json.dumps(install_dir),
        ANTI_CHEAT_SCAN_REMOTE_PY,
        json.dumps(HOLLOW_KNIGHT_DATA),
    )
    res = transport.run_python(py, timeout=timeout)
    appdata = ""
    localappdata = ""
    data_folder = ""
    has_ac = False
    scan_error = (res.stderr or "").strip() or "the handheld gave no usable answer"
    if res.ok and res.stdout.strip():
        try:
            info = json.loads(res.stdout)
            if isinstance(info, dict):
                has_ac = bool(info.get("has_anticheat", False))
                if isinstance(info.get("has_anticheat"), bool):
                    scan_error = str(info.get("scan_error") or "")
                appdata = str(info.get("appdata") or "")
                localappdata = str(info.get("localappdata") or "")
                data_folder = str(info.get("data_folder") or "")
        except json.JSONDecodeError:
            pass
    if for_change and scan_error and not has_ac:
        raise SafetyViolationError(
            f"Could not check this game for anti-cheat protection, so nothing was changed: {scan_error}"
        )
    resolved_dir = resolve_mod_folder(
        install_dir,
        adapter,
        appdata=appdata,
        localappdata=localappdata,
        data_folder=data_folder,
    )
    return resolved_dir, has_ac


# Lovely was called version.dll until 0.10 (September 2026).
LOVELY_FILES = ("winmm.dll", "version.dll")

# What each mod loader leaves in the game's folder; any one will do. Without the loader, the game ignores its mods.
LOADER_FILES: dict[str, list[Any]] = {
    "smapi": ["SMAPI", ["StardewModdingAPI.exe"]],
    "balatro": ["Lovely Injector", list(LOVELY_FILES)],
    "celeste": ["Everest", ["Celeste.Mod.mm.dll"]],
    "bepinex": ["BepInEx", ["BepInEx/core"]],
    # This file comes with the API. Its other files replace the game's own, so they prove nothing.
    "hollow-knight": ["the Modding API", [f"{d}/Managed/MMHOOK_Assembly-CSharp.dll" for d in HOLLOW_KNIGHT_DATA]],
}


def list_installed_mods(
    transport: HandheldTransport,
    install_dir: str,
    adapter: str = "generic",
    *,
    timeout: int = 15,
) -> dict[str, Any]:
    """List installed mods and disabled mods inside a discovered game directory."""
    install_dir = _game_folder(install_dir)
    clean_adapter = _normalize_adapter_name(adapter)
    if is_anti_cheat_protected("", install_dir):
        raise SafetyViolationError(
            "Anti-cheat protection was found in this game's folder. Ally Companion does not change it, because mods could get your account banned."
        )
    fallback_dir = resolve_mod_folder(install_dir, clean_adapter)
    py = (
        "import json, os\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + r"""
install_dir = %s
adapter = %s
fallback_dir = %s
%s
loader = %s
ignored_names = {"__macosx", ".ds_store", "thumbs.db", "desktop.ini", ".ally_companion_mods"}
hollow_knight_data = %s
if adapter == "hollow-knight":
    ignored_names.add("disabled")  # Lumafly keeps the mods it turned off in this folder

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

def _safe_isfile(p):
    try:
        return bool(p and os.path.isfile(p))
    except OSError:
        return False

def _safe_islink(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

has_ac = anti_cheat_in(install_dir)
if has_ac:
    print(json.dumps({"has_anticheat": True}))
    raise SystemExit(0)

if adapter == "bg3" and os.environ.get("LOCALAPPDATA"):
    mod_dir = os.path.join(os.environ["LOCALAPPDATA"], "Larian Studios", "Baldur's Gate 3", "Mods")
elif adapter == "balatro" and os.environ.get("APPDATA"):
    mod_dir = os.path.join(os.environ["APPDATA"], "Balatro", "Mods")
else:
    mod_dir = fallback_dir
    if adapter == "hollow-knight":
        for n in hollow_knight_data:
            if _safe_isdir(os.path.join(install_dir, n)):
                mod_dir = os.path.join(install_dir, n, "Managed", "Mods")

dis_dir = mod_dir + ".disabled"

tracked_rows = []
claimed_mod_dir_names = set()
seen_tracked_names = set()
norm_mod_dir = os.path.normcase(os.path.abspath(mod_dir)) if mod_dir else ""
candidate_bases = []
seen_base_norms = set()
for cand_b in (install_dir, mod_dir):
    if cand_b:
        nb = os.path.normcase(os.path.abspath(cand_b))
        if nb not in seen_base_norms:
            seen_base_norms.add(nb)
            candidate_bases.append(cand_b)

for base_root in candidate_bases:
    tracked_dir = os.path.join(base_root, ".ally_companion_mods")
    if not (_safe_isdir(tracked_dir) and not _safe_islink(tracked_dir)):
        continue
    try:
        t_entries = sorted(os.listdir(tracked_dir))
    except OSError:
        t_entries = []
    for t_fn in t_entries:
        if not t_fn.lower().endswith(".json"):
            continue
        t_fp = os.path.join(tracked_dir, t_fn)
        if not _safe_isfile(t_fp) or _safe_islink(t_fp):
            continue
        try:
            with open(t_fp, "r", encoding="utf-8") as tfh:
                t_meta = json.loads(tfh.read(262144))
        except (OSError, ValueError):
            continue
        if not isinstance(t_meta, dict):
            continue
        m_name = str(t_meta.get("mod_name") or "").strip()
        m_enabled = bool(t_meta.get("enabled", True))
        raw_files = t_meta.get("files") if isinstance(t_meta.get("files"), list) else []
        m_files = [str(rf).replace("\\", "/").strip("/") for rf in raw_files if str(rf).strip()]
        if not m_name or not m_files or m_name.lower() in seen_tracked_names:
            continue
        dis_stage = os.path.join(tracked_dir, ".disabled", m_name)
        any_present = False
        for rel_f in m_files:
            segs = [s for s in rel_f.split("/") if s]
            if not segs or ".." in segs:
                continue
            live_fp = os.path.join(base_root, *segs)
            check_fp = live_fp if m_enabled else os.path.join(dis_stage, *segs)
            if _safe_isfile(check_fp) or _safe_isdir(check_fp):
                any_present = True
            if norm_mod_dir:
                norm_live = os.path.normcase(os.path.abspath(live_fp))
                try:
                    if os.path.commonpath([norm_mod_dir, norm_live]) == norm_mod_dir and norm_live != norm_mod_dir:
                        rel_under_mod = os.path.relpath(live_fp, mod_dir).replace("\\", "/")
                        top_entry = rel_under_mod.split("/", 1)[0].strip().lower()
                        if top_entry:
                            claimed_mod_dir_names.add(top_entry)
                except ValueError:
                    pass
        if any_present:
            seen_tracked_names.add(m_name.lower())
            tracked_rows.append({
                "name": m_name,
                "enabled": m_enabled,
                "is_dir": True,
                "path": base_root,
                "multi_tree": True,
                "file_count": len(m_files),
            })

def scan(d, enabled):
    items = []
    if not _safe_isdir(d):
        return items
    try:
        entries = sorted(os.listdir(d))
    except OSError:
        return items
    for name in entries:
        low_n = name.lower()
        if low_n in ignored_names or name.startswith("."):
            continue
        if adapter == "bg3" and low_n == "info.json":
            continue
        if low_n in claimed_mod_dir_names:
            continue
        full = os.path.join(d, name)
        is_d = _safe_isdir(full)
        row = {"name": name, "enabled": enabled, "is_dir": is_d, "path": full}
        if adapter == "smapi" and is_d and not _safe_islink(full):
            mf = os.path.join(full, "manifest.json")
            try:
                if os.path.isfile(mf) and not _safe_islink(mf) and os.path.getsize(mf) <= 524288:
                    with open(mf, "r", encoding="utf-8-sig", errors="replace") as mfh:
                        row["_raw_manifest"] = mfh.read()
            except OSError:
                pass
        items.append(row)
    return items

def _steam_starts(app_id, program):
    # Whether Steam's own settings start the game with this program. None when that cannot be told. Only reads.
    cut = install_dir.replace("\\", "/").lower().find("/steamapps/common/")
    if cut < 0:
        return None
    roots = [install_dir[:cut]]
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            roots.append(str(winreg.QueryValueEx(key, "SteamPath")[0]))
    except (ImportError, OSError):
        pass
    for root in roots:
        texts = []
        try:
            for account in os.listdir(os.path.join(root, "userdata")):
                path = os.path.join(root, "userdata", account, "config", "localconfig.vdf")
                if os.path.isfile(path):
                    with open(path, encoding="utf-8", errors="replace") as fh:
                        texts.append(fh.read(32000000))
        except OSError:
            continue
        if not texts:
            continue
        for text in texts:
            for part in text.split('"%%s"' %% app_id)[1:]:
                part = part.lstrip()
                if not part.startswith("{"):
                    continue
                depth, end, quoted, skip = 0, len(part), False, False
                for at, ch in enumerate(part):
                    if skip:
                        skip = False
                    elif quoted:
                        skip, quoted = ch == "\\", ch != '"'
                    elif ch == '"':
                        quoted = True
                    elif ch in "{}":
                        depth += 1 if ch == "{" else -1
                        if not depth:
                            end = at
                            break
                low = part[:end].lower()
                if '"launchoptions"' in low and program.lower() in low:
                    return True
        return False
    return None

all_mods = tracked_rows + scan(mod_dir, True) + scan(dis_dir, False)
result = {"mod_dir": mod_dir, "exists": _safe_isdir(mod_dir) or bool(tracked_rows), "mods": all_mods}
if loader and _safe_isdir(install_dir):
    found = any(os.path.exists(os.path.join(install_dir, *f.split("/"))) for f in loader[1])
    result["loader"] = {"name": loader[0], "installed": found}
    if adapter == "smapi":
        starts = _steam_starts("413150", loader[1][0])
        if found:
            line = '"%%s" %%%%command%%%%' %% os.path.join(install_dir, loader[1][0])
            result["loader"]["start_line"] = line if starts is False else ""
        elif starts:
            result["loader"]["steam_wants_it"] = True
# Vortex writes down which files it put into a game. The list is empty again after "Purge Mods".
def _vortex_is_in(folder):
    try:
        lists = [n for n in os.listdir(folder) if n.lower().startswith("vortex.deployment") and n.lower().endswith(".json")]
    except OSError:
        return False
    for n in lists:
        try:
            with open(os.path.join(folder, n), encoding="utf-8-sig") as fh:
                if json.load(fh).get("files"):
                    return True
        except (OSError, ValueError, AttributeError):
            pass
    return False

try:
    parts = [os.path.join(install_dir, n) for n in sorted(os.listdir(install_dir))[:300]]
except OSError:
    parts = []
result["vortex"] = any(_vortex_is_in(d) for d in dict.fromkeys([install_dir, mod_dir, os.path.dirname(mod_dir), *parts]) if _safe_isdir(d))
print(json.dumps(result))
""" % (  # noqa: UP031
        json.dumps(install_dir),
        json.dumps(clean_adapter),
        json.dumps(fallback_dir),
        ANTI_CHEAT_SCAN_REMOTE_PY,
        json.dumps(LOADER_FILES.get(clean_adapter, [])),
        json.dumps(HOLLOW_KNIGHT_DATA),
    )
    )
    res = transport.run_python(py, timeout=timeout)
    # An empty list here would tell someone with 50 mods that they have none.
    parsed_out = parse_remote_json_result(res, "Could not read the mods on the handheld.")

    if isinstance(parsed_out, dict) and parsed_out.get("has_anticheat"):
        raise SafetyViolationError(
            "Anti-cheat protection was found in this game's folder. Ally Companion does not change it, because mods could get your account banned."
        )

    if isinstance(parsed_out, dict) and isinstance(parsed_out.get("mods"), list):
        from .sources import parse_lenient_manifest_json

        for row in parsed_out["mods"]:
            if not isinstance(row, dict):
                continue
            raw_mf = row.pop("_raw_manifest", None)
            if isinstance(raw_mf, str) and raw_mf.strip():
                try:
                    mdata = parse_lenient_manifest_json(raw_mf)
                    uid = str(mdata.get("UniqueID") or "").strip()
                    ver = str(mdata.get("Version") or "").strip()
                    if uid:
                        row["unique_id"] = uid
                    if ver:
                        row["version"] = ver
                except SafetyViolationError:
                    pass
    return parsed_out


def install_mod_archive(
    archive_path: Path,
    *,
    game_name: str,
    target_mod_dir: Path,
    backup_root: Path,
    dry_run: bool = True,
    max_bytes: int = MAX_UNCOMPRESSED_BYTES,
) -> dict[str, Any]:
    """Validate, back up existing files if needed, break hardlinks, and safely extract a local mod archive."""
    archive_p = Path(archive_path)
    target_p = Path(target_mod_dir)
    backup_p = Path(backup_root)

    if is_anti_cheat_protected(game_name, str(target_p)):
        raise SafetyViolationError(
            f"{game_name} uses online anti-cheat protection. Ally Companion locks modding for this game."
        )
    assert_safe_windows_target(str(target_p))
    summary = inspect_mod_archive(archive_p, max_bytes=max_bytes)
    if dry_run:
        return {
            "dry_run": True,
            "game_name": game_name,
            "archive": archive_p.name,
            "target_dir": str(target_p),
            "file_count": summary["file_count"],
            "has_fomod": summary["has_fomod"],
        }

    safe_stem = validate_single_folder_name(archive_p.stem, "mod folder")
    single_root = detect_single_mod_root_prefix(summary["members"])
    if single_root:
        safe_mod_folder = validate_single_folder_name(single_root, "mod folder")
        staging = target_p / safe_mod_folder
        extract_dest = target_p
    else:
        safe_mod_folder = safe_stem
        staging = target_p / safe_mod_folder
        extract_dest = staging

    existing = _walk_regular_files(staging)
    seen_existing = {p.resolve() for p in existing}
    planned_targets: list[Path] = []
    for member in summary["members"]:
        dest_cand = extract_dest / assert_safe_archive_member(member)
        planned_targets.append(dest_cand)
        try:
            if dest_cand.is_file() and not _is_link_or_junction(dest_cand):
                res_cand = dest_cand.resolve()
                if res_cand not in seen_existing:
                    seen_existing.add(res_cand)
                    existing.append(dest_cand)
        except OSError:
            continue

    import contextlib

    manifest_path = None
    if existing:
        manifest_path = record_rollback_manifest(
            backup_p,
            f"mod_overwrite_{safe_mod_folder}",
            str(staging),
            existing,
        )

    pid = os.getpid()
    staged_swaps: list[tuple[Path, Path]] = []
    prior_snapshots: list[tuple[Path, bytes | None, int | None]] = []
    hardlinks_broken = 0

    with tempfile.TemporaryDirectory() as tmp_extract_str:
        tmp_extract = Path(tmp_extract_str)
        extracted_raw = extract_mod_archive_to_staging(archive_p, tmp_extract, max_bytes=max_bytes)
        tmp_root_res = tmp_extract.resolve()
        extract_dest.mkdir(parents=True, exist_ok=True)
        dest_root_res = extract_dest.resolve()

        try:
            for s_idx, raw_fp in enumerate(extracted_raw):
                rel_sub = raw_fp.resolve().relative_to(tmp_root_res)
                dest_fp = (dest_root_res / rel_sub).resolve()
                if dest_fp != dest_root_res and dest_root_res not in dest_fp.parents:
                    raise SafetyViolationError(f"Extraction escaped target folder: {rel_sub}")
                if _is_link_or_junction(dest_fp) or (dest_fp.exists() and dest_fp.is_dir()):
                    raise SafetyViolationError(f"{dest_fp} is a folder or a link, so the mod can't replace it.")
                dest_fp.parent.mkdir(parents=True, exist_ok=True)
                leaf_name = dest_fp.name
                suffix_loc = f".ally_loc.{pid}.{s_idx}.tmp"
                if len(leaf_name) + len(suffix_loc) + 1 > 240:
                    stem_l, ext_l = os.path.splitext(leaf_name)
                    keep_l = max(16, 220 - len(suffix_loc) - len(ext_l))
                    leaf_name = stem_l[:keep_l] + ext_l
                tmp_dst = dest_fp.with_name(f".{leaf_name}{suffix_loc}")
                shutil.copy2(_lp_local(raw_fp), _lp_local(tmp_dst))
                staged_swaps.append((tmp_dst, dest_fp))

            written: list[Path] = []
            for tmp_dst, dest_fp in staged_swaps:
                prev_bytes = dest_fp.read_bytes() if (dest_fp.is_file() and not _is_link_or_junction(dest_fp)) else None
                prev_mode = dest_fp.stat().st_mode if prev_bytes is not None else None
                prior_snapshots.append((dest_fp, prev_bytes, prev_mode))
                if _break_hardlink_if_needed(dest_fp):
                    hardlinks_broken += 1
                elif prev_bytes is not None:
                    with contextlib.suppress(OSError):
                        os.chmod(dest_fp, stat.S_IWRITE | stat.S_IRUSR)
                os.replace(tmp_dst, dest_fp)
                written.append(dest_fp)
        except BaseException:
            for tmp_dst, _ in staged_swaps:
                with contextlib.suppress(OSError):
                    if tmp_dst.exists():
                        os.chmod(tmp_dst, stat.S_IWRITE | stat.S_IRUSR)
                    tmp_dst.unlink(missing_ok=True)
            rollback_complete = True
            for rb_idx, (dest_fp, prev_bytes, prev_mode) in enumerate(reversed(prior_snapshots)):
                try:
                    if dest_fp.exists():
                        os.chmod(dest_fp, stat.S_IWRITE | stat.S_IRUSR)
                    if prev_bytes is None:
                        dest_fp.unlink(missing_ok=True)
                    else:
                        rb_tmp = dest_fp.with_name(f".{dest_fp.name}.ally_loc_rb.{pid}.{rb_idx}.tmp")
                        rb_tmp.write_bytes(prev_bytes)
                        os.replace(rb_tmp, dest_fp)
                        if prev_mode is not None:
                            os.chmod(dest_fp, prev_mode)
                except OSError:
                    rollback_complete = False
            # The backup is the only copy left of anything that could not be put back.
            if rollback_complete and manifest_path is not None and manifest_path.parent.is_dir():
                shutil.rmtree(manifest_path.parent, ignore_errors=True)
            raise

    return {
        "dry_run": False,
        "ok": True,
        "game_name": game_name,
        "target_dir": str(staging),
        "installed_files": len(written),
        "hardlinks_broken": hardlinks_broken,
        "backup_manifest": str(manifest_path) if manifest_path else "",
    }


def remove_or_toggle_mod(
    *,
    target_mod_dir: Path,
    mod_name: str,
    action: str,
    backup_root: Path,
) -> dict[str, Any]:
    """Safely enable, disable (exFAT-safe folder move), or remove with backup and hardlink unlink."""
    if action not in ("enable", "disable", "remove"):
        raise ValueError(f"Unsupported mod action: {action}")
    safe_name = validate_single_folder_name(mod_name, "mod name")
    disabled_dir = target_mod_dir.parent / (target_mod_dir.name + ".disabled")
    active_item = target_mod_dir / safe_name
    disabled_item = disabled_dir / safe_name
    if (
        Path(os.path.abspath(str(active_item))).parent != Path(os.path.abspath(str(target_mod_dir)))
        or Path(os.path.abspath(str(disabled_item))).parent != Path(os.path.abspath(str(disabled_dir)))
    ):
        raise SafetyViolationError(f"Mod path escaped target folder: {mod_name}")

    if action == "disable":
        if not os.path.lexists(active_item):
            raise SafetyViolationError(f"{safe_name} is no longer in the Mods folder. Choose Refresh.")
        if os.path.lexists(disabled_item):
            raise SafetyViolationError(f"There is already a turned-off copy of {safe_name}. Remove one of them first.")
        disabled_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(active_item), str(disabled_item))
        return {"ok": True, "action": "disabled", "mod": safe_name}

    if action == "enable":
        if not os.path.lexists(disabled_item):
            raise SafetyViolationError(f"{safe_name} is no longer among the turned-off mods. Choose Refresh.")
        if os.path.lexists(active_item):
            raise SafetyViolationError(f"There is already a turned-on copy of {safe_name}. Remove one of them first.")
        target_mod_dir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(disabled_item), str(active_item))
        return {"ok": True, "action": "enabled", "mod": safe_name}

    target = active_item if os.path.lexists(active_item) else disabled_item
    if not os.path.lexists(target):
        raise SafetyViolationError(f"{safe_name} is no longer there. Choose Refresh.")
    is_link_target = _is_link_or_junction(target)
    if is_link_target:
        files: list[Path] = []
    elif target.is_file():
        files = [target]
    else:
        files = _walk_regular_files(target)
    manifest_path = record_rollback_manifest(backup_root, f"mod_remove_{safe_name}", str(target), files)
    hardlinks_broken = 0
    for fp in files:
        if _break_hardlink_if_needed(fp):
            hardlinks_broken += 1
    if is_link_target:
        _detach_link_or_junction(target)
    elif target.is_dir():
        shutil.rmtree(target, onerror=_clear_ro_on_rmtree)
    elif os.path.lexists(target):
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IRUSR)
        except OSError:
            pass
        target.unlink()
    if os.path.lexists(target):
        raise SafetyViolationError(
            f"{safe_name} was only partly removed because some files are in use. Close the game and try again. "
            f"The removed files are in {manifest_path.parent}."
        )
    return {
        "ok": True,
        "action": "removed",
        "mod": safe_name,
        "hardlinks_broken": hardlinks_broken,
        "backup_manifest": str(manifest_path),
    }


def get_backup_root_label(transport: HandheldTransport, preferred_data_root: str = "") -> str:
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    return f"{env.backup_root}\\ModBackups" if env.backup_root else ""


_CYBERPUNK_INSTALL_ROOT_DIRS = frozenset({"r6", "bin", "red4ext", "engine", "mods"})
_BEPINEX_INSTALL_ROOT_SUBS = frozenset({"config", "patchers", "core"})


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


def _strip_ci_prefix(rel_path: str, prefixes: tuple[str, ...]) -> str:
    low = rel_path.lower()
    for pref in prefixes:
        if low.startswith(pref):
            rest = rel_path[len(pref):].lstrip("/")
            if rest:
                return assert_safe_archive_member(rest)
    # Also check one wrapper folder above a structural adapter prefix, e.g. <Wrapper>/archive/pc/mod/...
    if "/" in rel_path:
        _, after_top = rel_path.split("/", 1)
        after_low = after_top.lower()
        for pref in prefixes:
            if after_low.startswith(pref):
                rest = after_top[len(pref):].lstrip("/")
                if rest:
                    return assert_safe_archive_member(rest)
    return rel_path


_THUNDERSTORE_PAGE_FILES = {"manifest.json", "icon.png", "readme.md", "changelog.md", "license", "license.md", "license.txt"}
_BEPINEX_OWN_FOLDERS = {"config", "core", "monomod", "patchers"}
_NOT_A_MOD_FOLDER = {"", "lovely", "assets", "src", "lib", "libs", "localization"}


def _plan_pairs_for_adapter(
    base_pairs: list[tuple[str, str]],
    *,
    adapter: str,
    safe_stem: str,
    is_fomod: bool = False,
) -> tuple[str, list[tuple[str, str]], bool]:
    """Normalize (archive_src, relative_dest) pairs for adapter target directory.

    Returns ``(mod_name, final_pairs, route_to_install_dir)``.
    """
    filtered = [(src, assert_safe_archive_member(dst)) for src, dst in base_pairs if not _is_archive_clutter_member(dst)]
    if not filtered:
        raise SafetyViolationError("There is nothing to install in this mod file.")

    clean_adapter = _normalize_adapter_name(adapter)

    if clean_adapter == "bg3":
        dests = [dst for _, dst in filtered]
        has_pak = any(d.lower().endswith(".pak") for d in dests)
        if has_pak:
            non_info = [(src, dst) for src, dst in filtered if posixpath.basename(dst).lower() != "info.json"]
            ni_dests = [dst for _, dst in non_info]
            top_dirs = {d.split("/", 1)[0].lower() for d in ni_dests if "/" in d}
            strip_single_top = len(top_dirs) == 1 and bool(ni_dests) and all("/" in d for d in ni_dests)
            bg3_pairs: list[tuple[str, str]] = []
            pak_names: list[str] = []
            for src, dst in non_info:
                if dst.lower().endswith(".pak"):
                    leaf = validate_single_folder_name(posixpath.basename(dst), "BG3 .pak filename")
                    pak_names.append(leaf)
                    bg3_pairs.append((src, assert_safe_archive_member(leaf)))
                elif strip_single_top:
                    stripped = dst.split("/", 1)[1]
                    bg3_pairs.append((src, assert_safe_archive_member(stripped)))
                else:
                    bg3_pairs.append((src, dst))
            mod_name = pak_names[0] if (len(pak_names) == 1 and len(bg3_pairs) == 1) else safe_stem
            return mod_name, bg3_pairs, False

    if clean_adapter == "cyberpunk":
        dests = [dst for _, dst in filtered]
        # Check for multi-tree RED4ext/CET/redscript layout targeting <install_dir> directly
        top_roots = {d.split("/", 1)[0].lower() for d in dests if "/" in d}
        has_multi_root = bool(top_roots & _CYBERPUNK_INSTALL_ROOT_DIRS) and top_roots.issubset(
            _CYBERPUNK_INSTALL_ROOT_DIRS | {"archive"}
        )
        if has_multi_root and all("/" in d for d in dests):
            return safe_stem, filtered, True

        cp_stripped = [
            (src, _strip_ci_prefix(dst, ("archive/pc/mod/", "pc/mod/")))
            for src, dst in filtered
        ]
        cp_dests = [dst for _, dst in cp_stripped]
        # Unwrap single wrapper folder containing .archive / .xl payloads (e.g. PanamMod/Panam.archive)
        if all("/" in d for d in cp_dests):
            cp_tops = {d.split("/", 1)[0].lower() for d in cp_dests}
            if len(cp_tops) == 1 and any(d.lower().endswith((".archive", ".xl")) for d in cp_dests):
                unwrapped = [d.split("/", 1)[1] for d in cp_dests]
                if all("/" not in u for u in unwrapped):
                    cp_stripped = [(src, assert_safe_archive_member(u)) for (src, _), u in zip(cp_stripped, unwrapped, strict=True)]
                    cp_dests = [dst for _, dst in cp_stripped]

        if any(d.lower().endswith((".archive", ".xl")) for d in cp_dests) and all("/" not in d for d in cp_dests):
            if len(cp_dests) == 1:
                return validate_single_folder_name(cp_dests[0], "mod name"), cp_stripped, False
            routed_cp = [
                (src, assert_safe_archive_member(f"archive/pc/mod/{dst}"))
                for src, dst in cp_stripped
            ]
            return validate_single_folder_name(safe_stem, "mod name"), routed_cp, True

        filtered = cp_stripped

    if clean_adapter == "bepinex":
        dests = [dst for _, dst in filtered]
        # Check if archive targets non-plugins BepInEx subfolders (e.g. BepInEx/config, BepInEx/patchers)
        bep_subs = {
            d.split("/")[1].lower()
            for d in dests
            if d.lower().startswith("bepinex/") and len(d.split("/")) >= 3
        }
        if (bep_subs & _BEPINEX_INSTALL_ROOT_SUBS) and all(d.lower().startswith("bepinex/") for d in dests):
            return safe_stem, filtered, True

        # Thunderstore mods name BepInEx's own folders at the top. Like its mod manager, give each mod a folder
        # inside them, except for settings.
        body = [(src, dst) for src, dst in filtered if dst.lower() not in _THUNDERSTORE_PAGE_FILES]
        inner = [(src, dst[len("bepinex/"):] if dst.lower().startswith("bepinex/") else dst) for src, dst in body]
        tops = {dst.split("/", 1)[0].lower() for _, dst in inner if "/" in dst}
        if tops & _BEPINEX_OWN_FOLDERS and tops <= _BEPINEX_OWN_FOLDERS | {"plugins"}:
            placed = []
            for src, dst in inner:
                top, _, rest = dst.partition("/") if "/" in dst else ("plugins", "", dst)
                own = "" if top.lower() == "config" else f"{safe_stem}/"
                placed.append((src, assert_safe_archive_member(f"BepInEx/{top.lower()}/{own}{rest}")))
            return safe_stem, placed, True

        has_bep_prefix = any(
            d.lower().startswith(("bepinex/plugins/", "plugins/"))
            or ("/" in d and d.split("/", 1)[1].lower().startswith("bepinex/plugins/"))
            for d in dests
        )
        if has_bep_prefix:
            bep_stripped = [
                (src, _strip_ci_prefix(dst, ("bepinex/plugins/", "plugins/")))
                for src, dst in filtered
            ]
            # If Thunderstore root metadata files sit alongside a single plugin folder, tuck them inside it
            plugin_folders = {
                dst.split("/", 1)[0]
                for _, dst in bep_stripped
                if "/" in dst
            }
            loose = {dst.lower() for _, dst in bep_stripped if "/" not in dst}
            if len(plugin_folders) == 1 and loose <= _THUNDERSTORE_PAGE_FILES:
                p_folder = next(iter(plugin_folders))
                validate_single_folder_name(p_folder, "mod folder")
                normalized_bep: list[tuple[str, str]] = []
                for src, dst in bep_stripped:
                    if "/" in dst:
                        normalized_bep.append((src, dst))
                    else:
                        normalized_bep.append((src, assert_safe_archive_member(f"{p_folder}/{dst}")))
                filtered = normalized_bep
            else:
                filtered = bep_stripped

    if clean_adapter == "balatro":
        # Some Thunderstore mods sit one folder below the site's own files. Lovely does not look that deep.
        tops = {dst.split("/", 1)[0] for _, dst in filtered if "/" in dst}
        loose = {dst.lower() for _, dst in filtered if "/" not in dst}
        top = next(iter(tops)) if len(tops) == 1 else ""
        holds_mod = any(dst.lower().startswith(f"{top.lower()}/lovely") or dst.lower().endswith(".lua") for _, dst in filtered)
        if "manifest.json" in loose and loose <= _THUNDERSTORE_PAGE_FILES and top.lower() not in _NOT_A_MOD_FOLDER and holds_mod:
            inside = [(src, dst) for src, dst in filtered if "/" in dst]
            return validate_single_folder_name(top, "mod folder"), inside, False

    dest_list = [dst for _, dst in filtered]
    single_root = detect_single_mod_root_prefix(dest_list, adapter=clean_adapter)
    if not single_root and is_fomod and dest_list and all("/" in d for d in dest_list):
        fomod_tops = {d.split("/", 1)[0].lower() for d in dest_list}
        if len(fomod_tops) == 1 and next(iter(fomod_tops)) not in {
            "fomod",
            "__macosx",
            "bepinex",
            "archive",
            "r6",
            "red4ext",
            "bin",
        }:
            single_root = dest_list[0].split("/", 1)[0]
    if single_root:
        mod_name = validate_single_folder_name(single_root, "mod folder")
        return mod_name, filtered, False
    if clean_adapter in ("bg3", "cyberpunk") and len(dest_list) == 1 and "/" not in dest_list[0]:
        mod_name = validate_single_folder_name(dest_list[0], "mod filename")
        return mod_name, filtered, False
    return (
        safe_stem,
        [(src, assert_safe_archive_member(f"{safe_stem}/{dst}")) for src, dst in filtered],
        False,
    )


def _unpack_smapi_installer(transport: HandheldTransport, archive: Path, install_dir: str, folder: Path) -> Path | None:
    """Turn SMAPI's installer into a zip of the files that belong beside the game. None for any other download.

    This follows "Manual install" in the readme SMAPI ships: unpack internal/windows/install.dat into the game's
    folder, then copy "Stardew Valley.deps.json" there to StardewModdingAPI.deps.json. Nothing has to be run.
    """
    most = 64 * 1024 * 1024
    try:
        with zipfile.ZipFile(archive) as z:
            files = [i for i in z.infolist() if not i.is_dir()]
            names = [i.filename.replace("\\", "/").lower() for i in files]
            if len(files) == 1 and re.search(r"(^|/)smapi[^/]*installer\.zip$", names[0]) and files[0].file_size <= most:
                inner = folder / "installer.zip"  # Nexus Mods' copy has the installer in a second zip
                inner.write_bytes(z.read(files[0]))
                return _unpack_smapi_installer(transport, inner, install_dir, folder)
            found = [i for i, n in zip(files, names, strict=True) if n.endswith("internal/windows/install.dat")]
            if len(found) != 1 or found[0].file_size > most:
                return None
            ready = folder / "SMAPI.zip"
            ready.write_bytes(z.read(found[0]))
        inspect_mod_archive(ready)
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError):
        return None  # the usual checks explain what is wrong with the file

    res = transport.run_python(
        "import base64, json, os\n"
        f"d = {json.dumps(install_dir)}\n"
        """
at = lambda *p: os.path.join(d, *p)
out = {"by_hand": os.path.isfile(at("StardewModdingAPI.exe")) and not os.path.isfile(at(".ally_companion_mods", "SMAPI.json"))}
if os.path.isfile(at("Stardew Valley.deps.json")):
    with open(at("Stardew Valley.deps.json"), "rb") as fh:
        out["deps"] = base64.b64encode(fh.read(4000000)).decode("ascii")
print(json.dumps(out))
""",
        timeout=20,
    )
    try:
        there = json.loads(res.stdout) if res.ok else None
    except json.JSONDecodeError:
        there = None
    if not isinstance(there, dict):
        raise SafetyViolationError("Could not look into the game's folder. Check that the handheld is awake, then try again.")
    if there.get("by_hand"):
        raise SafetyViolationError(
            "SMAPI is already there, put in by its own installer. To update it, unzip this file on the handheld and "
            "open \"install on Windows\"."
        )
    if not there.get("deps"):
        raise SafetyViolationError(
            "This does not look like a complete copy of Stardew Valley, so SMAPI was not added. A file that comes with "
            "the game, Stardew Valley.deps.json, is missing. In Steam, open the game's Properties > Installed Files and "
            "choose Verify."
        )
    with zipfile.ZipFile(ready, "a") as z:
        if "stardewmoddingapi.deps.json" not in {n.lower() for n in z.namelist()}:
            z.writestr("StardewModdingAPI.deps.json", base64.b64decode(there["deps"]))
    return ready


def missing_mod_note(members: list[str], adapter: str) -> str:
    """Say so before adding a file that the game's mod tool will not see as a mod."""
    if adapter != "smapi" or any(m.replace("\\", "/").rsplit("/", 1)[-1].lower() == "manifest.json" for m in members):
        return ""
    return (
        "This file has no SMAPI mod in it (no manifest.json), so the game may ignore it. "
        "Check the mod's page for how to install it."
    )


def _refuse_loader_download(members: list[str], adapter: str) -> None:
    """Explain what to do with a mod loader's own download. As a mod it would be copied and do nothing."""
    names = {m.replace("\\", "/").rsplit("/", 1)[-1].lower() for m in members}
    if "install on windows.bat" in names:
        raise SafetyViolationError(
            "This is the SMAPI installer, not a mod. On the handheld, unzip it and open \"install on Windows\". "
            "Then add your mods here."
        )
    if adapter == "smapi" and all(n.startswith("smapi") and n.endswith("installer.zip") for n in names):
        raise SafetyViolationError(
            "This is the SMAPI installer, not a mod. On the handheld, unzip it, unzip the file inside it too, and open "
            "\"install on Windows\". Then add your mods here."
        )
    if adapter == "smapi" and all(n.endswith(".zip") for n in names):
        raise SafetyViolationError(
            "This download has another .zip inside. Unzip it first, then add the .zip you find in it."
        )


def _loader_for_game_folder(members: list[str], adapter: str) -> tuple[str, list[tuple[str, str]]]:
    """Name the mod loader in this download, and pair its files with their place beside the game's own program."""
    paths = {m: m.replace("\\", "/") for m in members}
    low = {p.lower() for p in paths.values()}
    if adapter == "smapi" and {"stardewmoddingapi.exe", "stardewmoddingapi.dll", "stardewmoddingapi.deps.json"} <= low:
        return "SMAPI", list(paths.items())
    if adapter == "balatro" and not any(p.endswith(".lua") for p in low):
        # Thunderstore's copy adds a readme, an icon and a settings file, which do not belong beside the game.
        pairs = [(m, p) for m, p in paths.items() if p.lower() in LOVELY_FILES]
        return ("Lovely Injector", pairs) if pairs else ("", [])
    if adapter == "bepinex":
        # GitHub's download has them at the top. Thunderstore's have a folder, named after the game for some.
        packs = {p.removesuffix("winhttp.dll") for p in low if p.endswith("/winhttp.dll") and p.count("/") == 1}
        for folder in ("", *sorted(packs)):
            if folder + "winhttp.dll" in low and any(p.startswith(folder + "bepinex/core/") for p in low):
                inside = [(m, p[len(folder):]) for m, p in paths.items() if p.lower().startswith(folder)]
                return "BepInEx", [(m, p) for m, p in inside if p.lower() != "changelog.txt"]
    return "", []


def _refuse_two_lovelys(transport: HandheldTransport, install_dir: str, plan_pairs: list[tuple[str, str]]) -> None:
    """Stop before two versions of Lovely end up side by side. Its makers say to delete the old file first."""
    adding = {dst.lower() for _, dst in plan_pairs}
    other = [name for name in LOVELY_FILES if name not in adding]
    script = (
        f"import json, os\nd = {json.dumps(install_dir)}\n"
        f"print(json.dumps([n for n in {json.dumps(other)} if os.path.isfile(os.path.join(d, n))]))"
    )
    res = transport.run_python(script, timeout=15)
    try:
        left = json.loads(res.stdout) if res.ok else []
    except json.JSONDecodeError:
        left = []
    if left:
        raise SafetyViolationError(
            f"Another version of Lovely is already in the game's folder ({left[0]}), and the two do not work together. "
            "Remove Lovely Injector on the Installed page, or delete that file on the handheld. Then add this one again."
        )


def _build_archive_install_plan(
    archive_p: Path,
    *,
    adapter: str,
    fomod_selections: dict[str, Any] | None,
    max_bytes: int,
) -> tuple[dict[str, Any], dict[str, Any] | None, str, list[tuple[str, str]], bool]:
    summary = inspect_mod_archive(archive_p, max_bytes=max_bytes)
    safe_stem = validate_single_folder_name(archive_p.stem, "mod folder")
    members: list[str] = [m for m in summary["members"] if not _is_archive_clutter_member(m)]
    if not members:
        raise SafetyViolationError("There is nothing to install in this mod file.")
    _refuse_loader_download(members, adapter)

    if summary.get("has_fomod"):
        xml_text = read_fomod_xml_from_archive(archive_p, max_bytes=max_bytes)
        fomod_parsed = parse_fomod_xml(xml_text)
        raw_pairs = plan_fomod_install(xml_text, members, selections=fomod_selections)
        if not raw_pairs:
            raise SafetyViolationError("FOMOD configuration selected zero installable files.")
        mod_name, final_pairs, route_install_root = _plan_pairs_for_adapter(
            raw_pairs,
            adapter=adapter,
            safe_stem=safe_stem,
            is_fomod=True,
        )
        return summary, fomod_parsed, mod_name, final_pairs, route_install_root

    loader_name, loader_pairs = _loader_for_game_folder(members, adapter)
    if loader_name:
        return summary, None, loader_name, [(m, assert_safe_archive_member(dst)) for m, dst in loader_pairs], True

    base_pairs = [(m, m) for m in members]
    mod_name, final_pairs, route_install_root = _plan_pairs_for_adapter(
        base_pairs,
        adapter=adapter,
        safe_stem=safe_stem,
    )
    return summary, None, mod_name, final_pairs, route_install_root


def install_mod_via_transport(
    transport: HandheldTransport,
    archive_path: str | Path,
    *,
    game_id: str = "",
    game_name: str,
    install_dir: str,
    adapter: str = "generic",
    fomod_selections: dict[str, Any] | None = None,
    dry_run: bool = True,
    preferred_data_root: str = "",
    max_bytes: int = MAX_UNCOMPRESSED_BYTES,
    chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
    timeout: int | None = None,
) -> dict[str, Any]:
    """Preview or install a local .zip/.7z mod archive onto the target handheld over transport."""
    archive_p = Path(archive_path)
    clean_adapter = _normalize_adapter_name(adapter)
    if is_anti_cheat_protected(game_name, install_dir):
        raise SafetyViolationError(
            f"{game_name} uses online anti-cheat protection. Ally Companion locks modding for this game."
        )
    clean_install_dir = _game_folder(install_dir)

    if clean_adapter == "smapi" and archive_p.suffix.lower() == ".zip" and archive_p.is_file():
        with tempfile.TemporaryDirectory() as unpacked:
            smapi = _unpack_smapi_installer(transport, archive_p, clean_install_dir, Path(unpacked))
            if smapi:
                return install_mod_via_transport(
                    transport, smapi, game_id=game_id, game_name=game_name, install_dir=install_dir, adapter=adapter,
                    dry_run=dry_run, preferred_data_root=preferred_data_root, max_bytes=max_bytes,
                    chunk_size=chunk_size, timeout=timeout,
                )

    remote_mod_dir, remote_has_ac = _probe_remote_mod_context(
        transport, clean_install_dir, clean_adapter, for_change=True
    )
    if remote_has_ac:
        raise SafetyViolationError(
            f"Anti-cheat protection was found in the folder of {game_name}. Ally Companion does not change it, because mods could get your account banned."
        )
    _validate_remote_target_allow_posix(remote_mod_dir)

    summary, fomod_info, mod_name, plan_pairs, route_to_install_dir = _build_archive_install_plan(
        archive_p,
        adapter=clean_adapter,
        fomod_selections=fomod_selections,
        max_bytes=max_bytes,
    )
    if route_to_install_dir and mod_name == "Lovely Injector":
        _refuse_two_lovelys(transport, clean_install_dir, plan_pairs)
    if timeout is None:
        # Allows about 2 MB/s plus time per file, which slow microSD cards and virus scanning can need.
        timeout = 300 + int(summary["total_bytes"]) // (2 * 1024 * 1024) + len(plan_pairs) // 10
    effective_target_dir = clean_install_dir if route_to_install_dir else remote_mod_dir

    if dry_run:
        planned_rels = [dst for _, dst in plan_pairs]
        overwrite_count = 0
        probe_ow_py = r"""
import json, os

base_d = %s
rels = %s
m_name = %s
inst_d = %s
route_inst = %s
cnt = 0
try:
    if base_d and os.path.isdir(base_d):
        for r in rels:
            segs = [s for s in r.split("/") if s]
            if not segs:
                continue
            fp = os.path.join(base_d, *segs)
            try:
                if os.path.lexists(fp):
                    cnt += 1
            except OSError:
                pass
    if not route_inst and base_d and m_name:
        dis_item = os.path.join(base_d + ".disabled", m_name)
        if os.path.isfile(dis_item):
            cnt += 1
        elif os.path.isdir(dis_item):
            for r_d, _dn, fs_d in os.walk(dis_item, onerror=lambda _e: None):
                cnt += len(fs_d)
    t_base = inst_d if route_inst else base_d
    if t_base and m_name:
        t_dis = os.path.join(t_base, ".ally_companion_mods", ".disabled", m_name)
        if os.path.isdir(t_dis):
            for r_td, _dnt, fs_td in os.walk(t_dis, onerror=lambda _e: None):
                cnt += len(fs_td)
except OSError:
    cnt = 0
print(json.dumps({"overwrite_count": cnt}))
""" % (  # noqa: UP031
            json.dumps(effective_target_dir),
            json.dumps(planned_rels),
            json.dumps(mod_name),
            json.dumps(clean_install_dir),
            repr(bool(route_to_install_dir)),
        )
        ow_res = transport.run_python(probe_ow_py, timeout=15)
        if ow_res.ok and ow_res.stdout.strip():
            try:
                ow_obj = json.loads(ow_res.stdout)
                if isinstance(ow_obj, dict):
                    overwrite_count = max(0, int(ow_obj.get("overwrite_count") or 0))
            except (json.JSONDecodeError, TypeError, ValueError):
                overwrite_count = 0
        return {
            "dry_run": True,
            "game_id": game_id,
            "game_name": game_name,
            "adapter": clean_adapter,
            "archive": archive_p.name,
            "target_mod_dir": effective_target_dir,
            "mod_name": mod_name,
            "route_to_install_dir": bool(route_to_install_dir),
            "has_fomod": bool(summary["has_fomod"]),
            "fomod": fomod_info,
            "file_count": len(plan_pairs),
            "total_bytes": int(summary["total_bytes"]),
            "will_overwrite": overwrite_count > 0,
            "overwrite_count": overwrite_count,
            "planned_files": planned_rels,
            "warning": "" if route_to_install_dir else missing_mod_note(planned_rels, clean_adapter),
        }

    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        raise SafetyViolationError("Could not resolve a safe backup folder on the handheld.")
    _validate_remote_target_allow_posix(env.backup_root)

    staging_token = secrets.token_hex(6)
    safe_zip_name = f"mod_{staging_token}.zip"
    remote_staging_zip = _join_remote_path(env.backup_root, ".ally_staging", safe_zip_name)
    remote_mod_backups = _join_remote_path(env.backup_root, "ModBackups")

    with tempfile.TemporaryDirectory() as local_tmp:
        tmp_root = Path(local_tmp)
        raw_dir = tmp_root / "raw"
        extract_mod_archive_to_staging(archive_p, raw_dir, max_bytes=max_bytes, timeout=timeout)
        raw_resolved = raw_dir.resolve()

        index_lower: dict[str, Path] = {}
        for fp in _walk_regular_files(raw_resolved):
            rel_key = fp.relative_to(raw_resolved).as_posix().lower()
            index_lower[rel_key] = fp

        norm_zip_path = tmp_root / safe_zip_name
        materialized_bytes = 0
        with zipfile.ZipFile(norm_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zfw:
            for src_member, rel_dest in plan_pairs:
                safe_src = assert_safe_archive_member(src_member)
                safe_dst = assert_safe_archive_member(rel_dest)
                src_fp = index_lower.get(safe_src.lower())
                if src_fp is None or not src_fp.is_file():
                    raise SafetyViolationError("The mod file could not be read completely. Download it again.")
                materialized_bytes += int(src_fp.stat().st_size)
                if materialized_bytes > max_bytes:
                    raise SafetyViolationError("This mod is larger than 2 GiB when unpacked, which is more than this app installs.")
                zfw.write(src_fp, arcname=safe_dst)

        transport.upload_file(norm_zip_path, remote_staging_zip, chunk_size=chunk_size)

    py_apply = (
        "import datetime, hashlib, json, os, posixpath, re, shutil, stat, sys, zipfile\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + REMOTE_MOD_STATE_SNIPPET
        + r"""
staging_zip = %s
mod_dir = %s
backups_root = %s
mod_name = %s
game_name = %s
install_dir = %s
route_to_install_dir = %s
adapter = %s

reserved_stems = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}

def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()

def _safe_rel(rel_p):
    norm = (rel_p or "").replace("\\", "/").strip()
    if not norm or norm.startswith("/") or "\x00" in norm:
        raise ValueError(f"Unsafe archive entry: {rel_p!r}")
    parts = [p for p in norm.split("/") if p]
    if not parts:
        raise ValueError(f"Unsafe archive entry: {rel_p!r}")
    for seg in parts:
        if seg in (".", "..") or seg.endswith((".", " ")):
            raise ValueError(f"Unsafe archive segment: {rel_p!r}")
        if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in seg):
            raise ValueError(f"Unsafe filename character in archive segment: {rel_p!r}")
        if seg.split(".", 1)[0].strip().upper() in reserved_stems:
            raise ValueError(f"Reserved Windows device name in archive segment: {rel_p!r}")
    pnorm = posixpath.normpath(norm)
    if pnorm in ("", ".", "..") or pnorm.startswith("../"):
        raise ValueError(f"Traversal blocked in archive entry: {rel_p!r}")
    return pnorm, parts

def _safe_islink(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _assert_no_reparse_between(base_dir, target_file):
    cur_d = os.path.dirname(target_file)
    while cur_d and len(cur_d) >= len(base_dir):
        if _safe_islink(cur_d):
            raise RuntimeError(f"{cur_d} is a link to another place, so the mod was not installed.")
        nxt = os.path.dirname(cur_d)
        if nxt == cur_d:
            break
        cur_d = nxt

def _break_hardlink(dest_file):
    try:
        if _safe_islink(dest_file) or not os.path.isfile(dest_file):
            return False
        if os.stat(dest_file).st_nlink <= 1:
            return False
    except OSError:
        return False
    try:
        os.unlink(dest_file)
        return True
    except PermissionError:
        try:
            os.chmod(dest_file, stat.S_IWRITE)
            os.unlink(dest_file)
            return True
        except OSError as exc:
            raise RuntimeError(f"{dest_file} also belongs to another folder, and could not be separated from it ({exc}). Close the game, then try again.") from exc
    except OSError as exc:
        raise RuntimeError(f"{dest_file} also belongs to another folder, and could not be separated from it ({exc}). Close the game, then try again.") from exc

leftover_files = []
backed_up = {}

def _remove_backed_up_tree(root):
    # Removes only files that are in the backup; anything else is kept and reported.
    removed_hl = 0
    for fp in [root] if os.path.isfile(root) else _list_tree_strict(root):
        if _path_key(fp) not in backed_up:
            leftover_files.append(fp)
            continue
        try:
            removed_hl += os.stat(fp).st_nlink > 1
            _force_unlink(fp)
        except OSError:
            leftover_files.append(fp)
    _remove_empty_dirs(root)
    return removed_hl

backup_id = ""
manifest_path = ""
entry_dir = ""
installed_count = 0
hardlinks_broken = 0

try:
    if not os.path.isfile(staging_zip) or _safe_islink(staging_zip):
        raise RuntimeError("Uploaded staging archive was not found on the handheld.")
    if _safe_islink(mod_dir):
        raise RuntimeError("The Mods folder is a link to another place, so the mod was not installed.")

    with zipfile.ZipFile(staging_zip, "r") as zf:
        entries_plan = []
        overwritten = []
        created_files = []
        for info in zf.infolist():
            if info.is_dir():
                continue
            rel_norm, segs = _safe_rel(info.filename)
            dest_p = os.path.join(mod_dir, *segs)
            _assert_no_reparse_between(mod_dir, dest_p)
            if _safe_islink(dest_p) or (os.path.exists(dest_p) and os.path.isdir(dest_p)):
                raise RuntimeError(f"{dest_p} is a folder or a link, so the mod can't replace it.")
            entries_plan.append((info, rel_norm, dest_p))
            try:
                if os.path.isfile(dest_p) and not _safe_islink(dest_p):
                    overwritten.append((dest_p, rel_norm))
                elif not os.path.lexists(dest_p):
                    created_files.append(dest_p)
            except OSError:
                pass

        if os.name == "nt" and any(str(p).strip().startswith("/") for p in (mod_dir, backups_root, install_dir) if p):
            raise ValueError("Drive-less forward-slash target paths are blocked on Windows.")

        is_single_folder_mod = bool(entries_plan) and all(
            "/" in rel_n and rel_n.split("/", 1)[0].lower() == mod_name.lower()
            for _, rel_n, _ in entries_plan
        )
        is_single_loose_file = len(entries_plan) == 1 and "/" not in entries_plan[0][1]
        track_mod_manifest = bool(route_to_install_dir or (not is_single_folder_mod and not is_single_loose_file))
        tracked_base_dir = install_dir if route_to_install_dir else mod_dir

        tracked_meta_path = ""
        prev_tracked_meta = None
        if track_mod_manifest and tracked_base_dir:
            tracked_dir = os.path.join(tracked_base_dir, ".ally_companion_mods")
            tracked_meta_path = os.path.join(tracked_dir, f"{mod_name}.json")
            if os.path.isfile(tracked_meta_path) and not _safe_islink(tracked_meta_path):
                try:
                    with open(tracked_meta_path, "r", encoding="utf-8") as tfh:
                        prev_tracked_meta = json.loads(tfh.read(262144))
                except (OSError, ValueError):
                    prev_tracked_meta = None

        disabled_non_tracked_item = ""
        if not track_mod_manifest and mod_dir and mod_name:
            cand_dis_item = os.path.join(mod_dir + ".disabled", mod_name)
            if os.path.lexists(cand_dis_item):
                if _safe_islink(cand_dis_item):
                    raise RuntimeError(f"{cand_dis_item} is a link to another place, so the mod was not updated.")
                disabled_non_tracked_item = cand_dis_item
                seen_ow_nt = {os.path.normcase(os.path.abspath(p)) for p, _ in overwritten}
                if os.path.isfile(cand_dis_item):
                    k_nt = os.path.normcase(os.path.abspath(cand_dis_item))
                    if k_nt not in seen_ow_nt:
                        overwritten.append((cand_dis_item, os.path.basename(cand_dis_item)))
                elif os.path.isdir(cand_dis_item):
                    for fp_d in _list_tree_strict(cand_dis_item):
                        k_nt = _path_key(fp_d)
                        if k_nt not in seen_ow_nt:
                            seen_ow_nt.add(k_nt)
                            rel_d = f"{mod_name}/" + os.path.relpath(fp_d, cand_dis_item).replace("\\", "/")
                            overwritten.append((fp_d, rel_d))

        prev_tracked_dis_stage = ""
        if (
            track_mod_manifest
            and tracked_base_dir
            and isinstance(prev_tracked_meta, dict)
            and not bool(prev_tracked_meta.get("enabled", True))
        ):
            cand_t_dis = os.path.join(tracked_base_dir, ".ally_companion_mods", ".disabled", mod_name)
            if os.path.isdir(cand_t_dis):
                if _safe_islink(cand_t_dis):
                    raise RuntimeError(f"{cand_t_dis} is a link to another place, so the mod was not updated.")
                prev_tracked_dis_stage = cand_t_dis
                seen_ow_tr = {os.path.normcase(os.path.abspath(p)) for p, _ in overwritten}
                raw_prev_files = prev_tracked_meta.get("files") if isinstance(prev_tracked_meta.get("files"), list) else []
                for old_r in raw_prev_files:
                    try:
                        old_norm, old_segs = _safe_rel(str(old_r))
                    except ValueError:
                        continue
                    dis_fp = os.path.join(cand_t_dis, *old_segs)
                    k_tr = os.path.normcase(os.path.abspath(dis_fp))
                    if k_tr not in seen_ow_tr and os.path.isfile(dis_fp) and not _safe_islink(dis_fp):
                        seen_ow_tr.add(k_tr)
                        overwritten.append((dis_fp, old_norm))

        if overwritten or track_mod_manifest:
            stamp = datetime.datetime.now().astimezone().strftime("%%Y%%m%%d_%%H%%M%%S")
            safe_lbl = re.sub(r"[^A-Za-z0-9_-]+", "_", mod_name).strip("_") or "mod"
            action_tag = "overwrite" if overwritten else "install"
            cand = f"{stamp}_{action_tag}_{safe_lbl}"
            idx = 1
            while os.path.exists(os.path.join(backups_root, cand)):
                cand = f"{stamp}_{idx}_{action_tag}_{safe_lbl}"
                idx += 1
            backup_id = cand
            entry_dir = os.path.join(backups_root, cand)
            files_dir = os.path.join(entry_dir, "files")
            os.makedirs(files_dir, exist_ok=True)
            manifest_entries = []
            for b_idx, (orig_file, rel_norm) in enumerate(overwritten):
                b_name = f"{b_idx}_{os.path.basename(orig_file)}"
                b_dst = os.path.join(files_dir, b_name)
                shutil.copy2(orig_file, b_dst)
                backed_up[_path_key(orig_file)] = b_dst
                manifest_entries.append({
                    "original_path": orig_file,
                    "rel_path": rel_norm,
                    "backup_file": b_name,
                    "sha256": _sha256(b_dst),
                })
            manifest_obj = {
                "backup_id": backup_id,
                "action": f"mod_{action_tag}_{safe_lbl}",
                "game_name": game_name,
                "mod_name": mod_name,
                "target": mod_dir,
                "install_dir": tracked_base_dir if track_mod_manifest else "",
                "route_to_install_dir": bool(route_to_install_dir),
                "track_mod_manifest": bool(track_mod_manifest),
                "restore_disabled_non_tracked": bool(disabled_non_tracked_item),
                "created_files": created_files if (track_mod_manifest or overwritten) else [],
                "previous_tracked_mod_manifest": prev_tracked_meta,
                "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "entries": manifest_entries,
            }
            manifest_path = os.path.join(entry_dir, "manifest.json")
            _write_json_atomic(manifest_path, manifest_obj)

        os.makedirs(mod_dir, exist_ok=True)
        mod_root_abs = os.path.abspath(mod_dir)
        mod_root_real = os.path.normcase(os.path.realpath(mod_dir))
        pid = os.getpid()
        staged_swaps = []
        swapped_prior = []
        try:
            for s_idx, (info, rel_norm, dest_p) in enumerate(entries_plan):
                dest_abs = os.path.abspath(dest_p)
                if os.path.commonpath([mod_root_abs, dest_abs]) != mod_root_abs or dest_abs == mod_root_abs:
                    raise RuntimeError(f"Extraction target escaped mod directory: {dest_p}")
                _assert_no_reparse_between(mod_root_abs, dest_abs)
                os.makedirs(os.path.dirname(dest_abs), exist_ok=True)
                _assert_no_reparse_between(mod_root_abs, dest_abs)
                parent_real = os.path.normcase(os.path.realpath(os.path.dirname(dest_abs)))
                if os.path.commonpath([mod_root_real, parent_real]) != mod_root_real:
                    raise RuntimeError(f"{dest_p} is a link to another place, so the mod was not installed.")
                if _safe_islink(dest_abs) or (os.path.exists(dest_abs) and os.path.isdir(dest_abs)):
                    raise RuntimeError(f"{dest_abs} is a folder or a link, so the mod can't replace it.")
                tmp_abs = _safe_temp_sibling(dest_abs, f".ally_mod.{pid}.{s_idx}.tmp")
                staged_swaps.append((tmp_abs, dest_abs, rel_norm))
                with zf.open(info, "r") as rfh, open(tmp_abs, "wb") as wfh:
                    shutil.copyfileobj(rfh, wfh)

            for tmp_abs, dest_abs, _rel_norm in staged_swaps:
                prev_b = None
                prev_m = None
                if os.path.lexists(dest_abs):
                    prev_m = os.stat(dest_abs).st_mode
                    prev_b = backed_up.get(_path_key(dest_abs))
                    if prev_b is None:
                        raise RuntimeError(f"{dest_abs} appeared during the installation and is not in the backup.")
                swapped_prior.append((dest_abs, prev_b, prev_m))
                if _break_hardlink(dest_abs):
                    hardlinks_broken += 1
                elif prev_b is not None:
                    try:
                        os.chmod(dest_abs, stat.S_IWRITE | stat.S_IRUSR)
                    except OSError:
                        pass
                os.replace(tmp_abs, dest_abs)
                installed_count += 1
        except BaseException:
            rollback_complete = True
            for tmp_abs, _, _ in staged_swaps:
                try:
                    if os.path.isfile(tmp_abs):
                        os.chmod(tmp_abs, stat.S_IWRITE | stat.S_IRUSR)
                        os.remove(tmp_abs)
                except OSError:
                    pass
            for rb_i, (dest_abs, prev_b, prev_m) in enumerate(reversed(swapped_prior)):
                try:
                    if os.path.exists(dest_abs):
                        try:
                            os.chmod(dest_abs, stat.S_IWRITE | stat.S_IRUSR)
                        except OSError:
                            pass
                    if prev_b is None:
                        if os.path.isfile(dest_abs) and not _safe_islink(dest_abs):
                            os.remove(dest_abs)
                    else:
                        rb_tmp = _safe_temp_sibling(dest_abs, f".ally_mod_rb.{pid}.{rb_i}.tmp")
                        shutil.copyfile(prev_b, rb_tmp)
                        os.replace(rb_tmp, dest_abs)
                        if _sha256(dest_abs) != _sha256(prev_b):
                            raise OSError(f"{dest_abs} does not match its backup")
                        if prev_m is not None:
                            try:
                                os.chmod(dest_abs, prev_m)
                            except OSError:
                                pass
                except OSError:
                    rollback_complete = False
            # The backup is the only copy left of anything that could not be put back.
            if rollback_complete and entry_dir and os.path.isdir(entry_dir):
                shutil.rmtree(entry_dir, ignore_errors=True)
            raise

        if disabled_non_tracked_item:
            hardlinks_broken += _remove_backed_up_tree(disabled_non_tracked_item)
            dis_nt_parent = os.path.dirname(disabled_non_tracked_item)
            if os.path.isdir(dis_nt_parent) and not _safe_islink(dis_nt_parent):
                try:
                    if not os.listdir(dis_nt_parent):
                        os.rmdir(dis_nt_parent)
                except OSError:
                    pass

        if prev_tracked_dis_stage:
            hardlinks_broken += _remove_backed_up_tree(prev_tracked_dis_stage)
            dis_tr_parent = os.path.dirname(prev_tracked_dis_stage)
            if os.path.isdir(dis_tr_parent) and not _safe_islink(dis_tr_parent):
                try:
                    if not os.listdir(dis_tr_parent):
                        os.rmdir(dis_tr_parent)
                except OSError:
                    pass

        if track_mod_manifest and tracked_meta_path:
            os.makedirs(os.path.dirname(tracked_meta_path), exist_ok=True)
            merged_rels = []
            seen_rels = set()
            if (
                isinstance(prev_tracked_meta, dict)
                and bool(prev_tracked_meta.get("enabled", True))
                and isinstance(prev_tracked_meta.get("files"), list)
            ):
                for old_r in prev_tracked_meta["files"]:
                    cr = str(old_r).replace("\\", "/").strip("/")
                    if cr and cr.lower() not in seen_rels:
                        old_live_fp = os.path.join(tracked_base_dir, *[p for p in cr.split("/") if p])
                        if os.path.isfile(old_live_fp) and not _safe_islink(old_live_fp):
                            seen_rels.add(cr.lower())
                            merged_rels.append(cr)
            for _, rel_norm, _ in entries_plan:
                if rel_norm.lower() not in seen_rels:
                    seen_rels.add(rel_norm.lower())
                    merged_rels.append(rel_norm)
            tracked_payload = {
                "mod_name": mod_name,
                "adapter": adapter,
                "enabled": True,
                "files": merged_rels,
                "installed_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            }
            _write_json_atomic(tracked_meta_path, tracked_payload)

    print(json.dumps({
        "ok": True,
        "installed_files": installed_count,
        "hardlinks_broken": hardlinks_broken,
        "backup_id": backup_id,
        "backup_manifest": manifest_path,
        "leftover_files": leftover_files,
    }))
except Exception as exc:
    msg = str(exc)
    if entry_dir and os.path.isdir(entry_dir):
        msg += f" (the installation is incomplete; roll back the mod backup {backup_id} to undo it)"
    print(json.dumps({"ok": False, "error": msg, "backup_id": backup_id if entry_dir and os.path.isdir(entry_dir) else ""}))
    sys.exit(1)
finally:
    try:
        if os.path.isfile(staging_zip):
            os.remove(staging_zip)
    except OSError:
        pass
""" % (  # noqa: UP031
        json.dumps(remote_staging_zip),
        json.dumps(effective_target_dir),
        json.dumps(remote_mod_backups),
        json.dumps(mod_name),
        json.dumps(game_name),
        json.dumps(clean_install_dir),
        repr(bool(route_to_install_dir)),
        json.dumps(clean_adapter),
    )
    )

    out = _run_mod_change(
        transport,
        py_apply,
        operation="mods.install",
        action="mod installation",
        error_default="Remote mod extraction failed.",
        timeout=timeout,
    )
    leftover = [str(p) for p in out.get("leftover_files") or []]

    return {
        "dry_run": False,
        "ok": True,
        "game_id": game_id,
        "game_name": game_name,
        "adapter": clean_adapter,
        "mod_name": mod_name,
        "target_mod_dir": effective_target_dir,
        "installed_files": json_int(out.get("installed_files"), "installed file count"),
        "hardlinks_broken": json_int(out.get("hardlinks_broken"), "hard link count"),
        "backup_id": str(out.get("backup_id") or ""),
        "backup_manifest": str(out.get("backup_manifest") or ""),
        "leftover_files": leftover,
        "warnings": [f"{len(leftover)} file(s) of the older disabled copy were kept, including {leftover[0]}."]
        if leftover
        else [],
    }


def toggle_or_remove_mod_via_transport(
    transport: HandheldTransport,
    *,
    game_name: str,
    install_dir: str,
    adapter: str = "generic",
    mod_name: str,
    action: str,
    dry_run: bool = False,
    preferred_data_root: str = "",
    timeout: int = MOD_CHANGE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Enable, disable (exFAT-safe .disabled move), or remove an installed mod with rollback backup."""
    if action not in ("enable", "disable", "remove"):
        raise ValueError(f"Unsupported mod action: {action}")
    clean_adapter = _normalize_adapter_name(adapter)
    if is_anti_cheat_protected(game_name, install_dir):
        raise SafetyViolationError(
            f"{game_name} uses online anti-cheat protection. Modding operations are locked."
        )
    safe_name = validate_single_folder_name(mod_name, "mod name")
    clean_install_dir = _game_folder(install_dir)
    remote_mod_dir, remote_has_ac = _probe_remote_mod_context(
        transport, clean_install_dir, clean_adapter, for_change=True
    )
    if remote_has_ac:
        raise SafetyViolationError(
            f"Anti-cheat protection was found in the folder of {game_name}. Ally Companion does not change it, because mods could get your account banned."
        )
    _validate_remote_target_allow_posix(remote_mod_dir)

    backups_root = ""
    if action == "remove" or not dry_run:
        env = discover_environment(transport, preferred_data_root=preferred_data_root)
        if action == "remove" and not env.backup_root:
            raise SafetyViolationError("Could not resolve a safe backup folder before removing mod.")
        if env.backup_root:
            backups_root = _join_remote_path(env.backup_root, "ModBackups")

    py = (
        "import datetime, errno, hashlib, json, os, posixpath, re, shutil, stat, sys\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + REMOTE_MOD_STATE_SNIPPET
        + r"""
mod_dir = %s
mod_name = %s
action = %s
dry_run = %s
backups_root = %s
game_name = %s
install_dir = %s
adapter = %s

dis_dir = mod_dir + ".disabled"
active_item = os.path.join(mod_dir, mod_name)
disabled_item = os.path.join(dis_dir, mod_name)
structural_dirs = {"r6", "bin", "red4ext", "engine", "mods", "archive", "pc", "mod", "bepinex", "plugins", "config", "patchers", "core"}

def _safe_islink(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _detach_reparse_or_link(p):
    try:
        os.unlink(p)
    except (PermissionError, IsADirectoryError, OSError):
        os.rmdir(p)

def _clear_ro(func, path, _exc_info):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass

def _partial_removal_message(name, backup, left):
    return (
        f"{name} was only partly removed: {len(left)} item(s) are in use or protected, including {left[0]}. "
        f"Close the game and remove the mod again, or roll back the mod backup {backup} to restore it."
    )

def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()

def _safe_tracked_rel(rel_p):
    norm = (rel_p or "").replace("\\", "/").strip("/")
    if not norm or "\x00" in norm:
        raise ValueError(f"Invalid tracked mod path: {rel_p!r}")
    segs = [s for s in norm.split("/") if s]
    for s in segs:
        if s in (".", "..") or s.endswith((".", " ")) or any(ord(c) < 32 or c in '<>:"|?*' for c in s):
            raise ValueError(f"Unsafe tracked mod segment: {rel_p!r}")
    pnorm = posixpath.normpath(norm)
    if pnorm in ("", ".", "..") or pnorm.startswith("../"):
        raise ValueError(f"Traversal blocked in tracked mod path: {rel_p!r}")
    return pnorm, segs

def _prune_empty_parents(base_root, leaf_file):
    if not base_root:
        return
    base_abs = os.path.normcase(os.path.abspath(base_root))
    cur = os.path.dirname(os.path.abspath(leaf_file))
    while cur and os.path.normcase(cur) != base_abs:
        try:
            if os.path.commonpath([base_abs, os.path.normcase(cur)]) != base_abs:
                break
        except ValueError:
            break
        if os.path.basename(cur).lower() in structural_dirs:
            try:
                if not os.listdir(cur):
                    os.rmdir(cur)
            except OSError:
                break
        else:
            try:
                if os.path.isdir(cur) and not _safe_islink(cur) and not os.listdir(cur):
                    os.rmdir(cur)
                else:
                    break
            except OSError:
                break
        nxt = os.path.dirname(cur)
        if nxt == cur:
            break
        cur = nxt

def _find_tracked_manifest():
    norm_mod_dir = os.path.normcase(os.path.abspath(mod_dir)) if mod_dir else ""
    alias_matches = []
    candidate_bases = []
    seen_base_norms = set()
    for cand_b in (install_dir, mod_dir):
        if cand_b and os.path.isdir(cand_b):
            nb = os.path.normcase(os.path.abspath(cand_b))
            if nb not in seen_base_norms:
                seen_base_norms.add(nb)
                candidate_bases.append(cand_b)

    for base_root in candidate_bases:
        t_dir = os.path.join(base_root, ".ally_companion_mods")
        if not os.path.isdir(t_dir) or _safe_islink(t_dir):
            continue
        try:
            t_files = sorted(os.listdir(t_dir))
        except OSError:
            continue
        for fn in t_files:
            if not fn.lower().endswith(".json"):
                continue
            fp = os.path.join(t_dir, fn)
            if not os.path.isfile(fp) or _safe_islink(fp):
                continue
            try:
                with open(fp, "r", encoding="utf-8") as tfh:
                    meta = json.loads(tfh.read(262144))
            except (OSError, ValueError):
                continue
            if not isinstance(meta, dict):
                continue
            m_name = str(meta.get("mod_name") or "").strip()
            if not m_name:
                continue
            if m_name.lower() == mod_name.lower():
                return base_root, fp, meta
            if norm_mod_dir and isinstance(meta.get("files"), list):
                for rf in meta["files"]:
                    segs = [s for s in str(rf).replace("\\", "/").split("/") if s]
                    if not segs or ".." in segs:
                        continue
                    live_p = os.path.join(base_root, *segs)
                    try:
                        norm_live = os.path.normcase(os.path.abspath(live_p))
                        if os.path.commonpath([norm_mod_dir, norm_live]) == norm_mod_dir and norm_live != norm_mod_dir:
                            top_e = os.path.relpath(live_p, mod_dir).replace("\\", "/").split("/", 1)[0]
                            if top_e.lower() == mod_name.lower() or os.path.splitext(top_e)[0].lower() == mod_name.lower():
                                alias_matches.append((base_root, fp, meta))
                                break
                    except ValueError:
                        pass
    if len(alias_matches) == 1:
        return alias_matches[0]
    return None

try:
    tracked_hit = _find_tracked_manifest()
    if tracked_hit is not None:
        base_root, t_meta_fp, t_meta = tracked_hit
        t_name = str(t_meta.get("mod_name") or mod_name).strip()
        t_enabled = bool(t_meta.get("enabled", True))
        raw_tfiles = t_meta.get("files") if isinstance(t_meta.get("files"), list) else []
        t_dir = os.path.join(base_root, ".ally_companion_mods")
        dis_stage = os.path.join(t_dir, ".disabled", t_name)
        inst_abs = os.path.abspath(base_root)
        validated_tfiles = []
        for rf in raw_tfiles:
            rel_norm, segs = _safe_tracked_rel(str(rf))
            live_fp = os.path.abspath(os.path.join(base_root, *segs))
            if os.path.commonpath([inst_abs, live_fp]) != inst_abs or live_fp == inst_abs:
                raise RuntimeError(f"Tracked mod file escaped target root: {rf}")
            dis_fp = os.path.abspath(os.path.join(dis_stage, *segs))
            validated_tfiles.append((rel_norm, live_fp, dis_fp))

        if action in ("disable", "enable"):
            turn_on = action == "enable"
            if turn_on == t_enabled:
                raise RuntimeError(f"{'Disabled' if turn_on else 'Active'} mod not found: {t_name}")
            if not any(os.path.isfile(p) for _r, l_fp, d_fp in validated_tfiles for p in (l_fp, d_fp)):
                raise RuntimeError(f"{'Disabled' if turn_on else 'Active'} mod files not found: {t_name}")
            if not dry_run:
                journal = []
                asides = []
                try:
                    _toggle_tracked_mod(
                        t_meta_fp, t_meta, [(l, d) for _r, l, d in validated_tfiles], turn_on, journal, asides
                    )
                except Exception as exc:
                    raise RuntimeError(f"{exc} {_undo_note(_undo_journal(journal))}") from exc
                for aside in asides:
                    _force_unlink(aside)
                for _rel_n, l_fp, _d_fp in validated_tfiles:
                    if not turn_on:
                        _prune_empty_parents(base_root, l_fp)
                if turn_on:
                    _remove_empty_dirs(dis_stage)
            print(json.dumps({"ok": True, "dry_run": dry_run, "action": action + "d", "mod": t_name}))
        else:
            files_to_remove = []
            for rel_n, l_fp, d_fp in validated_tfiles:
                if os.path.isfile(l_fp) and not _safe_islink(l_fp):
                    files_to_remove.append((l_fp, l_fp, rel_n))
                elif os.path.isfile(d_fp) and not _safe_islink(d_fp):
                    files_to_remove.append((d_fp, l_fp, rel_n))
            if dry_run:
                print(json.dumps({"ok": True, "dry_run": True, "action": "remove", "mod": t_name, "file_count": len(files_to_remove)}))
            else:
                stamp = datetime.datetime.now().astimezone().strftime("%%Y%%m%%d_%%H%%M%%S")
                safe_lbl = re.sub(r"[^A-Za-z0-9_-]+", "_", t_name).strip("_") or "mod"
                cand = f"{stamp}_remove_{safe_lbl}"
                idx = 1
                while os.path.exists(os.path.join(backups_root, cand)):
                    cand = f"{stamp}_{idx}_remove_{safe_lbl}"
                    idx += 1
                entry_dir = os.path.join(backups_root, cand)
                files_dir = os.path.join(entry_dir, "files")
                os.makedirs(files_dir, exist_ok=True)
                manifest_entries = []
                for b_idx, (disk_src, restore_dest, rel_p) in enumerate(files_to_remove):
                    b_name = f"{b_idx}_{os.path.basename(restore_dest)}"
                    b_dst = os.path.join(files_dir, b_name)
                    shutil.copy2(disk_src, b_dst)
                    manifest_entries.append({
                        "original_path": restore_dest,
                        "rel_path": rel_p,
                        "backup_file": b_name,
                        "sha256": _sha256(b_dst),
                    })
                restore_meta = {
                    "mod_name": t_name,
                    "adapter": str(t_meta.get("adapter") or adapter),
                    "enabled": True,
                    "files": [rn for rn, _, _ in validated_tfiles],
                    "installed_at": str(t_meta.get("installed_at") or datetime.datetime.now().astimezone().isoformat(timespec="seconds")),
                }
                manifest_obj = {
                    "backup_id": cand,
                    "action": f"mod_remove_{safe_lbl}",
                    "game_name": game_name,
                    "mod_name": t_name,
                    "target": base_root,
                    "install_dir": base_root,
                    "restore_tracked_mod_manifest": restore_meta,
                    "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                    "entries": manifest_entries,
                }
                manifest_path = os.path.join(entry_dir, "manifest.json")
                _write_json_atomic(manifest_path, manifest_obj)
                hardlinks_broken = 0
                not_removed = []
                for disk_src, live_dest, _rel_p in files_to_remove:
                    try:
                        hardlinks_broken += os.stat(disk_src).st_nlink > 1
                        _force_unlink(disk_src)
                    except OSError as exc:
                        not_removed.append(f"{disk_src} ({exc})")
                    _prune_empty_parents(base_root, live_dest)
                if not_removed:
                    # The mod stays listed, so removing it can be tried again.
                    raise RuntimeError(_partial_removal_message(t_name, cand, not_removed))
                _remove_empty_dirs(dis_stage)
                if os.path.isfile(t_meta_fp):
                    try:
                        os.chmod(t_meta_fp, stat.S_IWRITE | stat.S_IRUSR)
                    except OSError:
                        pass
                    os.remove(t_meta_fp)
                dis_parent = os.path.join(t_dir, ".disabled")
                if os.path.isdir(dis_parent) and not os.listdir(dis_parent):
                    try:
                        os.rmdir(dis_parent)
                    except OSError:
                        pass
                if os.path.isdir(t_dir) and not os.listdir(t_dir):
                    try:
                        os.rmdir(t_dir)
                    except OSError:
                        pass
                print(json.dumps({
                    "ok": True,
                    "dry_run": False,
                    "action": "removed",
                    "mod": t_name,
                    "hardlinks_broken": hardlinks_broken,
                    "backup_id": cand,
                    "backup_manifest": manifest_path,
                }))
    elif action == "disable":
        if not os.path.lexists(active_item):
            raise RuntimeError(f"{mod_name} is no longer in the Mods folder. Choose Refresh.")
        if os.path.lexists(disabled_item):
            raise RuntimeError(f"There is already a turned-off copy of {mod_name}. Remove one of them first.")
        if not dry_run:
            os.makedirs(dis_dir, exist_ok=True)
            _move_item(active_item, disabled_item)
        print(json.dumps({"ok": True, "dry_run": dry_run, "action": "disabled", "mod": mod_name}))
    elif action == "enable":
        if not os.path.lexists(disabled_item):
            raise RuntimeError(f"{mod_name} is no longer among the turned-off mods. Choose Refresh.")
        if os.path.lexists(active_item):
            raise RuntimeError(f"There is already a turned-on copy of {mod_name}. Remove one of them first.")
        if not dry_run:
            os.makedirs(mod_dir, exist_ok=True)
            _move_item(disabled_item, active_item)
        print(json.dumps({"ok": True, "dry_run": dry_run, "action": "enabled", "mod": mod_name}))
    else:
        target = active_item if os.path.lexists(active_item) else (disabled_item if os.path.lexists(disabled_item) else "")
        if not target:
            raise RuntimeError(f"{mod_name} is no longer there. Choose Refresh.")
        target_is_link = _safe_islink(target)
        files = []
        if not target_is_link and os.path.isfile(target):
            files.append((target, os.path.basename(target)))
        elif not target_is_link and os.path.isdir(target):
            files = [(fp, os.path.relpath(fp, target).replace("\\", "/")) for fp in _list_tree_strict(target)]
        if dry_run:
            print(json.dumps({"ok": True, "dry_run": True, "action": "remove", "mod": mod_name, "file_count": len(files)}))
        else:
            stamp = datetime.datetime.now().astimezone().strftime("%%Y%%m%%d_%%H%%M%%S")
            safe_lbl = re.sub(r"[^A-Za-z0-9_-]+", "_", mod_name).strip("_") or "mod"
            cand = f"{stamp}_remove_{safe_lbl}"
            idx = 1
            while os.path.exists(os.path.join(backups_root, cand)):
                cand = f"{stamp}_{idx}_remove_{safe_lbl}"
                idx += 1
            entry_dir = os.path.join(backups_root, cand)
            files_dir = os.path.join(entry_dir, "files")
            os.makedirs(files_dir, exist_ok=True)
            manifest_entries = []
            for b_idx, (src_fp, rel_p) in enumerate(files):
                b_name = f"{b_idx}_{os.path.basename(src_fp)}"
                b_dst = os.path.join(files_dir, b_name)
                shutil.copy2(src_fp, b_dst)
                manifest_entries.append({
                    "original_path": src_fp,
                    "rel_path": rel_p,
                    "backup_file": b_name,
                    "sha256": _sha256(b_dst),
                })
            manifest_obj = {
                "backup_id": cand,
                "action": f"mod_remove_{safe_lbl}",
                "game_name": game_name,
                "mod_name": mod_name,
                "target": target,
                "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "entries": manifest_entries,
            }
            manifest_path = os.path.join(entry_dir, "manifest.json")
            _write_json_atomic(manifest_path, manifest_obj)
            hardlinks_broken = 0
            not_removed = []
            if target_is_link:
                _detach_reparse_or_link(target)
            else:
                for src_fp, _rel_p in files:
                    try:
                        hardlinks_broken += os.stat(src_fp).st_nlink > 1
                        _force_unlink(src_fp)
                    except OSError as exc:
                        not_removed.append(f"{src_fp} ({exc})")
                if os.path.isdir(target) and not not_removed:
                    shutil.rmtree(target, onerror=_clear_ro)
            if os.path.lexists(target):
                raise RuntimeError(_partial_removal_message(mod_name, cand, not_removed or [target]))
            print(json.dumps({
                "ok": True,
                "dry_run": False,
                "action": "removed",
                "mod": mod_name,
                "hardlinks_broken": hardlinks_broken,
                "backup_id": cand,
                "backup_manifest": manifest_path,
            }))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
    sys.exit(1)
""" % (  # noqa: UP031
        json.dumps(remote_mod_dir),
        json.dumps(safe_name),
        json.dumps(action),
        repr(bool(dry_run)),
        json.dumps(backups_root),
        json.dumps(game_name),
        json.dumps(clean_install_dir),
        json.dumps(clean_adapter),
    )
    )

    if dry_run:
        res = transport.run_python(py, timeout=timeout)
        return parse_remote_json_result(res, "Mod operation failed.", require_ok=True)
    return _run_mod_change(
        transport,
        py,
        operation=f"mods.{action}",
        action="mod change",
        error_default="Mod operation failed.",
        timeout=timeout,
    )


def list_mod_backups(
    transport: HandheldTransport,
    preferred_data_root: str = "",
    *,
    timeout: int = 25,
) -> dict[str, Any]:
    """List rollback manifests recorded under <backup_root>/ModBackups."""
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        return {"ok": False, "backup_dir": "", "backups": [], "error": "Could not resolve backup folder."}
    backups_dir = _join_remote_path(env.backup_root, "ModBackups")

    py = r"""
import json, os

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

def _safe_isfile(p):
    try:
        return bool(p and os.path.isfile(p))
    except OSError:
        return False

def _safe_islink(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _safe_listdir(p):
    try:
        return os.listdir(p)
    except OSError:
        return []

backups_dir = %s
if not backups_dir or not _safe_isdir(backups_dir):
    print(json.dumps({"ok": True, "backup_dir": backups_dir, "backups": []}))
    raise SystemExit(0)

items = []
for name in sorted(_safe_listdir(backups_dir), reverse=True):
    entry_dir = os.path.join(backups_dir, name)
    mpath = os.path.join(entry_dir, "manifest.json")
    if not _safe_isdir(entry_dir) or _safe_islink(entry_dir) or not _safe_isfile(mpath):
        continue
    try:
        with open(mpath, "r", encoding="utf-8") as fh:
            meta = json.loads(fh.read())
        entries = meta.get("entries") if isinstance(meta.get("entries"), list) else []
        created_list = meta.get("created_files") if isinstance(meta.get("created_files"), list) else []
        files_dir = os.path.join(entry_dir, "files")
        total_b = 0
        if _safe_isdir(files_dir):
            for fn in _safe_listdir(files_dir):
                fp = os.path.join(files_dir, fn)
                if _safe_isfile(fp) and not _safe_islink(fp):
                    try:
                        total_b += int(os.stat(fp).st_size)
                    except OSError:
                        continue
        items.append({
            "backup_id": name,
            "action": str(meta.get("action") or ""),
            "game_name": str(meta.get("game_name") or ""),
            "mod_name": str(meta.get("mod_name") or ""),
            "target": str(meta.get("target") or ""),
            "created_at": str(meta.get("created_at") or ""),
            "file_count": len(entries) + len(created_list),
            "total_bytes": total_b,
        })
    except (OSError, ValueError):
        continue

items.sort(key=lambda x: (x.get("created_at", ""), x.get("backup_id", "")), reverse=True)
print(json.dumps({"ok": True, "backup_dir": backups_dir, "backups": items}))
""" % json.dumps(backups_dir)  # noqa: UP031

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return {"ok": False, "backup_dir": backups_dir, "backups": [], "error": (res.stderr or "List failed").strip()}
    return json.loads(res.stdout)


def rollback_mod_backup_via_transport(
    transport: HandheldTransport,
    *,
    backup_id: str,
    dry_run: bool = True,
    preferred_data_root: str = "",
    timeout: int = MOD_CHANGE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Verify SHA-256 digests and atomically restore files from <backup_root>/ModBackups/<backup_id>."""
    safe_id = validate_single_folder_name(backup_id, "backup ID")
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        raise SafetyViolationError("Could not resolve a safe backup folder for mod rollback.")
    backups_dir = _join_remote_path(env.backup_root, "ModBackups")

    py = (
        "import datetime, hashlib, json, os, posixpath, re, shutil, stat, sys\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + REMOTE_MOD_STATE_SNIPPET
        + r"""
backups_dir = %s
backup_id = %s
dry_run = %s

blocked_win_prefixes = (
    "c:\\windows", "c:\\programdata", "c:\\recovery", "c:\\boot", "c:\\efi",
    "c:\\system volume information", "c:\\$recycle.bin",
    "c:\\program files\\windowsapps", "c:\\program files\\asus", "c:\\program files (x86)\\asus",
)
blocked_posix_prefixes = (
    "/windows", "/programdata", "/recovery", "/boot", "/efi",
    "/system volume information", "/$recycle.bin",
    "/program files/windowsapps", "/program files/asus", "/program files (x86)/asus",
    "/etc", "/usr", "/bin", "/sbin", "/system", "/library",
    "/mnt/c/windows", "/mnt/c/programdata", "/mnt/c/recovery", "/mnt/c/boot", "/mnt/c/efi",
    "/mnt/c/system volume information", "/mnt/c/$recycle.bin",
    "/mnt/c/program files/windowsapps", "/mnt/c/program files/asus", "/mnt/c/program files (x86)/asus",
)
blocked_subpaths = ("\\appdata\\local\\asus", "\\appdata\\local\\microsoft\\windows", "\\ntuser.dat")
shortname_re = re.compile(r"^(?:progra|window|winnt|recove|system|users|docume|appdat|\$recyc)[a-z0-9_$-]*~\d+$", re.I)
reserved_stems = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}

def _safe_islink(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _validate_dest(raw_p):
    cleaned = (raw_p or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise ValueError("Invalid restore destination path.")
    if cleaned.startswith(("\\\\", "//", "\\")):
        raise ValueError("UNC or drive-less backslash destinations are blocked.")
    segs = [s for s in cleaned.replace("\\", "/").split("/") if s]
    if ".." in segs:
        raise ValueError(f"Path traversal blocked in restore destination: {raw_p}")
    for s in segs:
        if len(s) == 2 and s[1] == ":" and s[0].isalpha():
            continue
        if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in s):
            raise ValueError(f"Unsafe or NTFS stream character blocked in restore destination: {raw_p}")
        if s.endswith((".", " ")) or shortname_re.match(s) or shortname_re.match(s.rstrip(". ")):
            raise ValueError(f"Protected or trailing-dot/space segment blocked in restore destination: {raw_p}")
        if s.split(".", 1)[0].strip().upper() in reserved_stems:
            raise ValueError(f"Reserved Windows filename blocked in restore destination: {raw_p}")
    if cleaned.startswith("/"):
        if os.name == "nt":
            raise ValueError(f"Drive-less forward-slash path blocked on Windows: {raw_p}")
        if "\\" in cleaned or cleaned.rstrip("/") == "":
            raise ValueError(f"Invalid POSIX restore destination: {raw_p}")
        pclean = posixpath.normpath(cleaned).rstrip("/")
        plow = "/" + "/".join(seg.rstrip(". ").lower() for seg in pclean.split("/") if seg)
        if pclean in ("", ".") or plow in ("/", "/users", "/mnt/c", "/mnt/c/users"):
            raise ValueError(f"Protected root blocked: {raw_p}")
        for pref in blocked_posix_prefixes:
            if plow == pref or plow.startswith(pref + "/"):
                raise ValueError(f"Protected system folder blocked: {raw_p}")
        for sub in blocked_subpaths:
            if sub.replace("\\", "/") in plow:
                raise ValueError(f"Protected user folder blocked: {raw_p}")
        return
    if not re.match(r"^[A-Za-z]:[/\\]", cleaned):
        raise ValueError(f"Restore destination must be an absolute drive-qualified path: {raw_p}")
    wlow = os.path.normpath(cleaned).rstrip("\\").lower()
    if len(wlow) <= 3 or wlow == "c:\\users":
        raise ValueError(f"Protected root blocked: {raw_p}")
    for pref in blocked_win_prefixes:
        if wlow == pref or wlow.startswith(pref + "\\"):
            raise ValueError(f"Protected system folder blocked: {raw_p}")
    for sub in blocked_subpaths:
        if sub in wlow:
            raise ValueError(f"Protected user folder blocked: {raw_p}")

def _assert_no_reparse_ancestors(target_root, dest_file):
    if _safe_islink(target_root):
        raise RuntimeError(f"{target_root} is a link to another place, so nothing was undone there.")
    cur_d = os.path.dirname(dest_file)
    stop_len = len(target_root) if target_root else 4
    while cur_d and len(cur_d) >= stop_len:
        if _safe_islink(cur_d):
            raise RuntimeError(f"{cur_d} is a link to another place, so nothing was undone there.")
        nxt = os.path.dirname(cur_d)
        if nxt == cur_d:
            break
        cur_d = nxt

def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(65536)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

entry_dir = os.path.join(backups_dir, backup_id)
mpath = os.path.join(entry_dir, "manifest.json")
files_dir = os.path.abspath(os.path.join(entry_dir, "files"))

try:
    if not os.path.isfile(mpath) or _safe_islink(mpath):
        raise RuntimeError(f"Mod backup manifest not found: {backup_id}")
    with open(mpath, "r", encoding="utf-8") as fh:
        manifest = json.loads(fh.read())
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        raise RuntimeError("Malformed mod backup manifest.")
    manifest_target = str(manifest.get("target") or "").strip()
    if manifest_target:
        _validate_dest(manifest_target)

    plan = []
    seen_dests = set()
    for idx, item in enumerate(entries):
        orig_p = str(item.get("original_path") or "").strip()
        bfile = str(item.get("backup_file") or "").strip()
        exp_sha = str(item.get("sha256") or "").strip().lower()
        if not orig_p or not bfile or "/" in bfile or "\\" in bfile or not re.fullmatch(r"[0-9a-f]{64}", exp_sha):
            raise RuntimeError(f"Invalid manifest entry at index {idx}.")
        _validate_dest(orig_p)
        _assert_no_reparse_ancestors(manifest_target, orig_p)
        bsrc = os.path.abspath(os.path.join(files_dir, bfile))
        if os.path.dirname(bsrc) != files_dir or not os.path.isfile(bsrc) or _safe_islink(bsrc):
            raise RuntimeError(f"A file is missing from this backup ({bfile}), so the undo was stopped.")
        act_sha = _sha256(bsrc).lower()
        if act_sha != exp_sha:
            raise RuntimeError(f"A file in this backup is damaged ({bfile}), so the undo was stopped.")
        if _safe_islink(orig_p) or (os.path.exists(orig_p) and os.path.isdir(orig_p)):
            raise RuntimeError(f"{orig_p} is a folder or a link, so the backup can't replace it.")
        dest_key = os.path.normcase(os.path.abspath(orig_p))
        if dest_key in seen_dests:
            raise RuntimeError(f"Duplicate restore destination in manifest: {orig_p}")
        seen_dests.add(dest_key)
        plan.append((bsrc, orig_p, exp_sha))

    inst_dir = str(manifest.get("install_dir") or "").strip()
    m_mod_name = str(manifest.get("mod_name") or "").strip()
    is_tracked_rb = bool(manifest.get("route_to_install_dir") or manifest.get("track_mod_manifest") or manifest.get("restore_tracked_mod_manifest"))
    if inst_dir and m_mod_name:
        _validate_dest(inst_dir)

    raw_created = manifest.get("created_files") if isinstance(manifest.get("created_files"), list) else []
    created_to_remove = []
    extra_disabled_to_remove = []
    target_norm_abs = os.path.normcase(os.path.abspath(manifest_target)) if manifest_target else ""
    inst_norm_abs = os.path.normcase(os.path.abspath(inst_dir)) if inst_dir else ""
    for cf_raw in raw_created:
        cf_p = str(cf_raw or "").strip()
        if not cf_p:
            continue
        _validate_dest(cf_p)
        _assert_no_reparse_ancestors(manifest_target, cf_p)
        if _safe_islink(cf_p) or (os.path.exists(cf_p) and os.path.isdir(cf_p)):
            raise RuntimeError(f"{cf_p} is a folder or a link now, so it was not removed.")
        cf_key = os.path.normcase(os.path.abspath(cf_p))
        if target_norm_abs:
            try:
                if os.path.commonpath([target_norm_abs, cf_key]) != target_norm_abs or cf_key == target_norm_abs:
                    raise RuntimeError(f"created_files path escaped manifest target: {cf_p}")
            except ValueError as exc:
                raise RuntimeError(f"created_files path escaped manifest target: {cf_p}") from exc
        if cf_key not in seen_dests:
            created_to_remove.append(cf_p)

        if is_tracked_rb and inst_dir and m_mod_name and inst_norm_abs:
            try:
                if os.path.commonpath([inst_norm_abs, cf_key]) == inst_norm_abs and cf_key != inst_norm_abs:
                    rel_inst = os.path.relpath(os.path.abspath(cf_p), os.path.abspath(inst_dir))
                    if not rel_inst.startswith("..") and rel_inst != ".":
                        dis_cf = os.path.join(inst_dir, ".ally_companion_mods", ".disabled", m_mod_name, rel_inst)
                        dis_cf_key = os.path.normcase(os.path.abspath(dis_cf))
                        if dis_cf_key not in seen_dests and not _safe_islink(dis_cf):
                            extra_disabled_to_remove.append((dis_cf, os.path.join(inst_dir, ".ally_companion_mods", ".disabled")))
            except ValueError:
                pass
        elif not is_tracked_rb and manifest_target and m_mod_name and target_norm_abs:
            try:
                if os.path.commonpath([target_norm_abs, cf_key]) == target_norm_abs and cf_key != target_norm_abs:
                    rel_mt = os.path.relpath(os.path.abspath(cf_p), os.path.abspath(manifest_target))
                    if not rel_mt.startswith("..") and rel_mt != ".":
                        dis_nt_cf = os.path.join(manifest_target + ".disabled", rel_mt)
                        dis_nt_key = os.path.normcase(os.path.abspath(dis_nt_cf))
                        if dis_nt_key not in seen_dests and not _safe_islink(dis_nt_cf):
                            extra_disabled_to_remove.append((dis_nt_cf, manifest_target + ".disabled"))
            except ValueError:
                pass

    all_plan_files = [p[1] for p in plan] + created_to_remove

    if dry_run:
        print(json.dumps({
            "ok": True,
            "dry_run": True,
            "backup_id": backup_id,
            "action": str(manifest.get("action") or ""),
            "file_count": len(all_plan_files),
            "files": all_plan_files,
        }))
        sys.exit(0)

    # Work out everything this rollback touches, and back all of it up, before the first change.
    tracked_ok = bool(inst_dir and m_mod_name and os.path.isdir(inst_dir) and not _safe_islink(inst_dir))
    t_dir = os.path.join(inst_dir, ".ally_companion_mods") if tracked_ok else ""
    t_fp = os.path.join(t_dir, f"{m_mod_name}.json") if tracked_ok else ""
    dis_root_dir = os.path.join(t_dir, ".disabled") if tracked_ok else ""
    new_tmeta = None
    drop_tmeta = False
    trees = []
    if tracked_ok:
        dis_mod_dir = os.path.join(dis_root_dir, m_mod_name)
        if isinstance(manifest.get("restore_tracked_mod_manifest"), dict):
            new_tmeta = manifest["restore_tracked_mod_manifest"]
        elif bool(manifest.get("route_to_install_dir") or manifest.get("track_mod_manifest")):
            if isinstance(manifest.get("previous_tracked_mod_manifest"), dict):
                new_tmeta = manifest["previous_tracked_mod_manifest"]
            else:
                drop_tmeta = True
        if drop_tmeta or (new_tmeta is not None and bool(new_tmeta.get("enabled", True))):
            trees.append(dis_mod_dir)
    dis_nt_root = ""
    if not is_tracked_rb and manifest_target and m_mod_name and plan:
        if bool(manifest.get("restore_disabled_non_tracked")):
            trees.append(os.path.join(manifest_target, m_mod_name))
        else:
            dis_nt_root = manifest_target + ".disabled"
            trees.append(os.path.join(dis_nt_root, m_mod_name))

    writes = [dest_p for _b, dest_p, _s in plan] + ([t_fp] if new_tmeta is not None else [])
    write_keys = {_path_key(p) for p in writes}
    removals = list(created_to_remove) + [p for p, _stop in extra_disabled_to_remove] + ([t_fp] if drop_tmeta else [])
    for tree in trees:
        if os.path.lexists(tree) and not _safe_islink(tree):
            removals.extend([tree] if os.path.isfile(tree) else _list_tree_strict(tree))
    seen_rm = set()
    unique_removals = []
    for p in removals:
        if _path_key(p) not in write_keys and _path_key(p) not in seen_rm and os.path.isfile(p) and not _safe_islink(p):
            seen_rm.add(_path_key(p))
            unique_removals.append(p)
    removals = unique_removals

    stamp = datetime.datetime.now().astimezone().strftime("%%Y%%m%%d_%%H%%M%%S")
    safe_lbl = re.sub(r"[^A-Za-z0-9_-]+", "_", m_mod_name).strip("_") or "mod"
    pre_id = f"{stamp}_pre_rollback_{safe_lbl}"
    idx = 1
    while os.path.exists(os.path.join(backups_dir, pre_id)):
        pre_id = f"{stamp}_{idx}_pre_rollback_{safe_lbl}"
        idx += 1
    pre_files = os.path.join(backups_dir, pre_id, "files")
    os.makedirs(pre_files)
    saved = []
    new_files = []
    for p in writes + removals:
        if _safe_islink(p):
            raise RuntimeError(f"Refusing to replace a link: {p}")
        if not os.path.lexists(p):
            new_files.append(p)
            continue
        b_name = f"{len(saved)}.bak"
        shutil.copy2(p, os.path.join(pre_files, b_name))
        saved.append({
            "original_path": p,
            "backup_file": b_name,
            "sha256": _sha256(os.path.join(pre_files, b_name)),
        })
    touched = [os.path.abspath(p) for p in writes + removals]
    if manifest_target:
        touched.append(os.path.abspath(manifest_target))
    pre_target = os.path.commonpath(touched) if touched else ""
    if touched and _path_key(pre_target) == _path_key(touched[0]):
        pre_target = os.path.dirname(pre_target)
    _write_json_atomic(os.path.join(backups_dir, pre_id, "manifest.json"), {
        "backup_id": pre_id,
        "action": f"mod_pre_rollback_{safe_lbl}",
        "game_name": str(manifest.get("game_name") or ""),
        "target": pre_target,
        "created_files": new_files,
        "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "entries": saved,
    })

    def _put_back():
        failed = []
        for entry in saved:
            dest = entry["original_path"]
            try:
                if os.path.isfile(dest) and _sha256(dest) == entry["sha256"]:
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                tmp = _safe_temp_sibling(dest, f".ally_rb_undo.{os.getpid()}.tmp")
                shutil.copy2(os.path.join(pre_files, entry["backup_file"]), tmp)
                if os.path.lexists(dest):
                    _force_unlink(dest)
                os.replace(tmp, dest)
            except OSError as exc:
                failed.append(f"{dest} ({exc})")
        for p in new_files:
            try:
                if os.path.isfile(p):
                    _force_unlink(p)
            except OSError as exc:
                failed.append(f"{p} ({exc})")
        return failed

    staged = []
    try:
        for s_idx, (bsrc, dest_p, exp_sha) in enumerate(plan):
            os.makedirs(os.path.dirname(os.path.abspath(dest_p)), exist_ok=True)
            _assert_no_reparse_ancestors(manifest_target, dest_p)
            tmp_p = _safe_temp_sibling(dest_p, f".ally_rb.{os.getpid()}.{s_idx}.tmp")
            staged.append((tmp_p, dest_p))
            shutil.copy2(bsrc, tmp_p)
            if _sha256(tmp_p).lower() != exp_sha:
                raise RuntimeError(f"{dest_p} was not copied correctly, so the undo was stopped.")
        for tmp_p, dest_p in staged:
            if os.path.lexists(dest_p):
                _force_unlink(dest_p)
            os.replace(tmp_p, dest_p)
        for p in removals:
            _force_unlink(p)
        if new_tmeta is not None:
            os.makedirs(t_dir, exist_ok=True)
            _write_json_atomic(t_fp, new_tmeta)
    except BaseException as exc:
        for tmp_p, _dest_p in staged:
            try:
                if os.path.lexists(tmp_p):
                    _force_unlink(tmp_p)
            except OSError:
                pass
        raise RuntimeError(
            f"{exc} {_undo_note(_put_back())} The files from before the rollback are in the mod backup {pre_id}."
        ) from exc

    # Only empty folders are left to tidy up now.
    def _prune_up(leaf, stop_root):
        cur_d = os.path.dirname(os.path.abspath(leaf))
        while stop_root and _path_key(cur_d) != _path_key(stop_root) and os.path.dirname(cur_d) != cur_d:
            try:
                if _safe_islink(cur_d):
                    break
                os.rmdir(cur_d)
            except FileNotFoundError:
                pass
            except OSError:
                break
            cur_d = os.path.dirname(cur_d)

    for cf_p in created_to_remove:
        _prune_up(cf_p, manifest_target)
    for dis_cf_p, dis_stop_root in extra_disabled_to_remove:
        _prune_up(dis_cf_p, dis_stop_root)
    for tree in trees:
        _remove_empty_dirs(tree)
    for d in (dis_root_dir, t_dir, dis_nt_root):
        if d and not _safe_islink(d):
            try:
                os.rmdir(d)
            except OSError:
                pass

    print(json.dumps({
        "ok": True,
        "dry_run": False,
        "backup_id": backup_id,
        "action": str(manifest.get("action") or ""),
        "restored_count": len(all_plan_files),
        "restored_files": all_plan_files,
        "pre_rollback_backup_id": pre_id,
    }))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
    sys.exit(1)
""" % (  # noqa: UP031
        json.dumps(backups_dir),
        json.dumps(safe_id),
        repr(bool(dry_run)),
    )
    )

    if dry_run:
        res = transport.run_python(py, timeout=timeout)
        return parse_remote_json_result(res, "Mod rollback failed.", require_ok=True)
    return _run_mod_change(
        transport,
        py,
        operation="mods.rollback",
        action="mod rollback",
        error_default="Mod rollback failed.",
        timeout=timeout,
    )


def check_game_update_mod_guard(
    transport: HandheldTransport,
    *,
    appid: str,
    install_dir: str,
    adapter: str = "generic",
    preferred_data_root: str = "",
    acknowledge: bool = False,
    timeout: int = 25,
) -> dict[str, Any]:
    """Compare Steam appmanifest buildid against <backup_root>/ModSnapshots/<appid>.json to warn after patches."""
    safe_appid = assert_safe_steam_appid(appid)
    clean_adapter = _normalize_adapter_name(adapter)
    _game_folder(install_dir)
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        raise SafetyViolationError("Could not resolve a safe backup folder for mod update snapshots.")
    snapshots_dir = _join_remote_path(env.backup_root, "ModSnapshots")
    fallback_mod_dir = resolve_mod_folder(install_dir, clean_adapter)

    py = r"""
import datetime, json, os, re

appid = %s
install_dir = %s
adapter = %s
fallback_mod_dir = %s
steam_libs = %s
snapshots_dir = %s
acknowledge = %s

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

def _safe_isfile(p):
    try:
        return bool(p and os.path.isfile(p))
    except OSError:
        return False

def _safe_listdir(p):
    try:
        return sorted(os.listdir(p))
    except OSError:
        return []

def parse_acf(txt):
    out = {}
    for m in re.finditer(r'"([A-Za-z0-9_]+)"\s+"([^"]*)"', txt):
        if m.group(1) not in out:
            out[m.group(1)] = m.group(2)
    return out

if adapter == "bg3" and os.environ.get("LOCALAPPDATA"):
    mod_dir = os.path.join(os.environ["LOCALAPPDATA"], "Larian Studios", "Baldur's Gate 3", "Mods")
elif adapter == "balatro" and os.environ.get("APPDATA"):
    mod_dir = os.path.join(os.environ["APPDATA"], "Balatro", "Mods")
else:
    mod_dir = fallback_mod_dir
    if adapter == "hollow-knight":
        for n in %s:
            if _safe_isdir(os.path.join(install_dir, n)):
                mod_dir = os.path.join(install_dir, n, "Managed", "Mods")

acf_candidates = [
    os.path.abspath(os.path.join(install_dir, "..", "..", f"appmanifest_{appid}.acf")),
]
for lib in steam_libs:
    acf_candidates.append(os.path.join(lib, "steamapps", f"appmanifest_{appid}.acf"))

acf_path = ""
meta = {}
for cand in acf_candidates:
    if _safe_isfile(cand):
        acf_path = cand
        try:
            with open(cand, "r", encoding="utf-8", errors="replace") as fh:
                meta = parse_acf(fh.read())
        except OSError:
            meta = {}
        break

cur_buildid = str(meta.get("buildid") or "").strip()
auto_update = str(meta.get("AutoUpdateBehavior") or "0").strip()
game_name = str(meta.get("name") or os.path.basename(install_dir.rstrip("\\/")) or appid).strip()
active_mods = _safe_listdir(mod_dir) if _safe_isdir(mod_dir) else []

os.makedirs(snapshots_dir, exist_ok=True)
snap_file = os.path.join(snapshots_dir, f"{appid}.json")
now_iso = datetime.datetime.now().astimezone().isoformat(timespec="seconds")

prev_buildid = ""
if _safe_isfile(snap_file):
    try:
        with open(snap_file, "r", encoding="utf-8") as sfh:
            sdata = json.loads(sfh.read())
        prev_buildid = str(sdata.get("buildid") or "").strip()
    except (OSError, ValueError):
        prev_buildid = ""

if not prev_buildid or acknowledge:
    rec = {
        "appid": appid,
        "game_name": game_name,
        "buildid": cur_buildid,
        "recorded_at": now_iso,
    }
    with open(snap_file, "w", encoding="utf-8", newline="\n") as wfh:
        wfh.write(json.dumps(rec, indent=2) + "\n")
    changed = False
    if not prev_buildid:
        prev_buildid = cur_buildid
else:
    changed = bool(cur_buildid and prev_buildid and cur_buildid != prev_buildid)

warning = ""
if changed:
    warning = (
        f"{game_name} updated on Steam (build {prev_buildid} -> {cur_buildid}). "
        "Verify your mod loader and active mods support the latest game patch before launching."
    )

print(json.dumps({
    "ok": True,
    "appid": appid,
    "game_name": game_name,
    "acf_path": acf_path,
    "current_buildid": cur_buildid,
    "previous_buildid": prev_buildid,
    "buildid_changed": changed,
    "auto_update_behavior": auto_update,
    "update_on_launch_only": auto_update == "1",
    "active_mod_count": len(active_mods),
    "snapshot_path": snap_file,
    "warning": warning,
}))
""" % (  # noqa: UP031
        json.dumps(safe_appid),
        json.dumps(install_dir),
        json.dumps(clean_adapter),
        json.dumps(fallback_mod_dir),
        json.dumps(env.steam_libraries),
        json.dumps(snapshots_dir),
        repr(bool(acknowledge)),
        json.dumps(HOLLOW_KNIGHT_DATA),
    )

    res = transport.run_python(py, timeout=timeout)
    return parse_remote_json_result(res, "Could not check game update mod guard.")


def set_steam_update_on_launch_guard(
    transport: HandheldTransport,
    *,
    acf_path: str,
    enable: bool = True,
    dry_run: bool = True,
    timeout: int = 20,
    proc_timeout: int = 10,
) -> dict[str, Any]:
    """Toggle AutoUpdateBehavior ('1' = update on launch vs '0' = automatic) in a Steam .acf while Steam is closed."""
    clean_acf = _validate_remote_target_allow_posix(acf_path)
    leaf = Path(clean_acf.replace("\\", "/")).name
    if not re.fullmatch(r"appmanifest_\d{1,12}\.acf", leaf, flags=re.IGNORECASE):
        raise SafetyViolationError(f"This is not one of Steam's own game files: {leaf}")

    ps_procs = "(Get-Process -ErrorAction SilentlyContinue | Select-Object -ExpandProperty ProcessName) -join ','"
    proc_res = transport.run_powershell(ps_procs, timeout=proc_timeout)
    running = {p.strip().lower().removesuffix(".exe") for p in proc_res.stdout.split(",") if p.strip()}
    if not proc_res.ok or not running:
        raise SafetyViolationError(
            "Could not check whether Steam is running, so nothing was changed: "
            f"{(proc_res.stderr or 'the process list was empty').strip()}"
        )
    if running & {"steam", "steamservice", "steamwebhelper"}:
        raise SafetyViolationError("Steam is currently running. Close it completely, then change this setting.")

    target_val = "1" if enable else "0"
    py = r"""
import json, os, re, shutil, sys

acf_path = %s
target_val = %s
dry_run = %s

if not os.path.isfile(acf_path) or os.path.islink(acf_path):
    print(json.dumps({"ok": False, "error": f"Steam no longer has this game on the handheld: {acf_path}"}))
    sys.exit(1)

# latin-1 maps every byte to one character and back, so all other content and line endings stay as they are.
with open(acf_path, "rb") as fh:
    raw = fh.read().decode("latin-1")
eol = "\r\n" if "\r\n" in raw else "\n"

m_cur = re.search(r'"AutoUpdateBehavior"\s+"([^"]*)"', raw)
cur_val = m_cur.group(1) if m_cur else "0"

if dry_run:
    print(json.dumps({
        "ok": True,
        "dry_run": True,
        "acf_path": acf_path,
        "previous_value": cur_val,
        "target_value": target_val,
    }))
    sys.exit(0)

bak_path = acf_path + ".ally_companion.bak"
if not os.path.isfile(bak_path):
    shutil.copy2(acf_path, bak_path)

if m_cur:
    updated = re.sub(
        r'("AutoUpdateBehavior"\s+")([^"]*)(")',
        lambda m: f"{m.group(1)}{target_val}{m.group(3)}",
        raw,
        count=1,
    )
else:
    idx = raw.rfind("}")
    if idx == -1:
        print(json.dumps({"ok": False, "error": "Steam's file for this game is damaged, so nothing was changed."}))
        sys.exit(1)
    updated = raw[:idx] + f'\t"AutoUpdateBehavior"\t\t"{target_val}"{eol}' + raw[idx:]

tmp_path = acf_path + f".tmp.{os.getpid()}"
with open(tmp_path, "wb") as wfh:
    wfh.write(updated.encode("latin-1"))
    wfh.flush()
    os.fsync(wfh.fileno())

with open(tmp_path, "rb") as rfh:
    verify_txt = rfh.read().decode("latin-1")
m_ver = re.search(r'"AutoUpdateBehavior"\s+"([^"]*)"', verify_txt)
if not m_ver or m_ver.group(1) != target_val:
    os.remove(tmp_path)
    print(json.dumps({"ok": False, "error": "Failed to verify written AutoUpdateBehavior value."}))
    sys.exit(1)

os.replace(tmp_path, acf_path)
print(json.dumps({
    "ok": True,
    "dry_run": False,
    "acf_path": acf_path,
    "backup_path": bak_path,
    "previous_value": cur_val,
    "target_value": target_val,
}))
""" % (  # noqa: UP031
        json.dumps(clean_acf),
        json.dumps(target_val),
        repr(bool(dry_run)),
    )

    res = transport.run_python(py, timeout=timeout)
    return parse_remote_json_result(res, "Failed updating Steam appmanifest.", require_ok=True)


def _game_profile_folder_key(game_id: str, game_name: str) -> str:
    raw = (game_id or game_name or "game").strip().lower()
    slug = re.sub(r"[^a-z0-9._-]+", "_", raw).strip("_.")
    return validate_single_folder_name(slug[:48] or "game", "game profile key")


def list_mod_profiles(
    transport: HandheldTransport,
    *,
    game_id: str = "",
    game_name: str = "",
    preferred_data_root: str = "",
    timeout: int = 20,
) -> dict[str, Any]:
    """List saved mod enable/disable profiles under <backup_root>/ModProfiles."""
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        return {"ok": False, "profiles_dir": "", "profiles": [], "error": "Could not resolve backup folder."}
    base_dir = _join_remote_path(env.backup_root, "ModProfiles")
    game_key = _game_profile_folder_key(game_id, game_name) if (game_id or game_name) else ""

    py = r"""
import json, os

base_dir = %s
game_key = %s

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

def _safe_islink(p):
    try:
        return bool(p and os.path.islink(p))
    except OSError:
        return False

def _safe_listdir(p):
    try:
        return sorted(os.listdir(p))
    except OSError:
        return []

if not _safe_isdir(base_dir):
    print(json.dumps({"ok": True, "profiles_dir": base_dir, "profiles": []}))
    raise SystemExit(0)

keys = [game_key] if game_key else _safe_listdir(base_dir)
profiles = []
for gk in keys:
    gdir = os.path.join(base_dir, gk)
    if not _safe_isdir(gdir) or _safe_islink(gdir):
        continue
    for fn in _safe_listdir(gdir):
        if not fn.lower().endswith(".json"):
            continue
        fp = os.path.join(gdir, fn)
        try:
            with open(fp, "r", encoding="utf-8") as fh:
                data = json.loads(fh.read())
            profiles.append({
                "game_key": gk,
                "profile_name": str(data.get("profile_name") or fn[:-5]),
                "game_id": str(data.get("game_id") or ""),
                "game_name": str(data.get("game_name") or ""),
                "created_at": str(data.get("created_at") or ""),
                "enabled_mods": list(data.get("enabled_mods") or []),
                "disabled_mods": list(data.get("disabled_mods") or []),
            })
        except (OSError, ValueError):
            continue

print(json.dumps({"ok": True, "profiles_dir": base_dir, "profiles": profiles}))
""" % (json.dumps(base_dir), json.dumps(game_key))  # noqa: UP031

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return {"ok": False, "profiles_dir": base_dir, "profiles": [], "error": (res.stderr or "List failed").strip()}
    return json.loads(res.stdout)


def save_mod_profile(
    transport: HandheldTransport,
    *,
    game_id: str = "",
    game_name: str,
    install_dir: str,
    adapter: str = "generic",
    profile_name: str,
    preferred_data_root: str = "",
    timeout: int = 25,
) -> dict[str, Any]:
    """Save active vs .disabled mod state for a game into <backup_root>/ModProfiles/<game_key>/<profile>.json."""
    safe_profile = validate_single_folder_name(profile_name, "profile name")
    clean_adapter = _normalize_adapter_name(adapter)
    game_key = _game_profile_folder_key(game_id, game_name)
    clean_install_dir = _game_folder(install_dir)
    remote_mod_dir, remote_has_ac = _probe_remote_mod_context(
        transport, clean_install_dir, clean_adapter, for_change=True
    )
    if remote_has_ac or is_anti_cheat_protected(game_name, clean_install_dir):
        raise SafetyViolationError(f"{game_name} uses online anti-cheat protection.")

    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        raise SafetyViolationError("Could not resolve a safe backup folder for mod profiles.")
    game_profiles_dir = _join_remote_path(env.backup_root, "ModProfiles", game_key)

    py = _REMOTE_MOD_PRELUDE + r"""
import datetime, json, os

mod_dir = %s
install_dir = %s
profiles_dir = %s
profile_name = %s
game_id = %s
game_name = %s
adapter = %s

ignored_names = {"__macosx", ".ds_store", "thumbs.db", "desktop.ini", ".ally_companion_mods"}
if adapter == "hollow-knight":
    ignored_names.add("disabled")

def _safe_islink(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _safe_listdir(p):
    # An unreadable folder must stop the save; an empty profile would later look like "disable everything".
    return sorted(os.listdir(p)) if os.path.isdir(p) else []

tracked_enabled = set()
tracked_disabled = set()
claimed_mod_dir_names = set()
norm_mod_dir = os.path.normcase(os.path.abspath(mod_dir)) if mod_dir else ""
seen_bases = set()
for base_root in (install_dir, mod_dir):
    if not base_root or not os.path.isdir(base_root):
        continue
    nb = os.path.normcase(os.path.abspath(base_root))
    if nb in seen_bases:
        continue
    seen_bases.add(nb)
    t_dir = os.path.join(base_root, ".ally_companion_mods")
    if not os.path.isdir(t_dir) or _safe_islink(t_dir):
        continue
    for fn in _safe_listdir(t_dir):
        if not fn.lower().endswith(".json"):
            continue
        fp = os.path.join(t_dir, fn)
        if not os.path.isfile(fp) or _safe_islink(fp):
            continue
        try:
            with open(fp, "r", encoding="utf-8") as tfh:
                meta = json.loads(tfh.read(262144))
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        m_name = str(meta.get("mod_name") or "").strip()
        m_en = bool(meta.get("enabled", True))
        raw_files = meta.get("files") if isinstance(meta.get("files"), list) else []
        if not m_name or not raw_files:
            continue
        dis_stage = os.path.join(t_dir, ".disabled", m_name)
        any_present = False
        for rf in raw_files:
            segs = [s for s in str(rf).replace("\\", "/").split("/") if s]
            if not segs or ".." in segs:
                continue
            live_fp = os.path.join(base_root, *segs)
            chk_fp = live_fp if m_en else os.path.join(dis_stage, *segs)
            if os.path.exists(chk_fp):
                any_present = True
            if norm_mod_dir:
                try:
                    nl = os.path.normcase(os.path.abspath(live_fp))
                    if os.path.commonpath([norm_mod_dir, nl]) == norm_mod_dir and nl != norm_mod_dir:
                        top_e = os.path.relpath(live_fp, mod_dir).replace("\\", "/").split("/", 1)[0].strip().lower()
                        if top_e:
                            claimed_mod_dir_names.add(top_e)
                except ValueError:
                    pass
        if any_present:
            if m_en:
                tracked_enabled.add(m_name)
            else:
                tracked_disabled.add(m_name)

def _filter_mod_entries(items):
    out = []
    for n in items:
        nl = n.lower()
        if nl in ignored_names or nl in claimed_mod_dir_names or n.startswith("."):
            continue
        if adapter == "bg3" and nl == "info.json":
            continue
        out.append(n)
    return out

dis_dir = mod_dir + ".disabled"
enabled = sorted(tracked_enabled | set(_filter_mod_entries(_safe_listdir(mod_dir))))
disabled = sorted(tracked_disabled | set(_filter_mod_entries(_safe_listdir(dis_dir))))

os.makedirs(profiles_dir, exist_ok=True)
out_file = os.path.join(profiles_dir, f"{profile_name}.json")
payload = {
    "profile_name": profile_name,
    "game_id": game_id,
    "game_name": game_name,
    "adapter": adapter,
    "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "enabled_mods": enabled,
    "disabled_mods": disabled,
}
_write_json_atomic(out_file, payload)

print(json.dumps({"ok": True, "profile_path": out_file, **payload}))
""" % (  # noqa: UP031
        json.dumps(remote_mod_dir),
        json.dumps(clean_install_dir),
        json.dumps(game_profiles_dir),
        json.dumps(safe_profile),
        json.dumps(game_id),
        json.dumps(game_name),
        json.dumps(clean_adapter),
    )

    res = transport.run_python(py, timeout=timeout)
    return parse_remote_json_result(res, "Failed saving mod profile.")


def apply_mod_profile(
    transport: HandheldTransport,
    *,
    game_id: str = "",
    game_name: str,
    install_dir: str,
    adapter: str = "generic",
    profile_name: str,
    dry_run: bool = True,
    preferred_data_root: str = "",
    timeout: int = MOD_CHANGE_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    """Preview or apply a saved mod profile after recording a pre_switch_<stamp> safety snapshot."""
    safe_profile = validate_single_folder_name(profile_name, "profile name")
    clean_adapter = _normalize_adapter_name(adapter)
    game_key = _game_profile_folder_key(game_id, game_name)
    clean_install_dir = _game_folder(install_dir)
    remote_mod_dir, remote_has_ac = _probe_remote_mod_context(
        transport, clean_install_dir, clean_adapter, for_change=True
    )
    if remote_has_ac or is_anti_cheat_protected(game_name, clean_install_dir):
        raise SafetyViolationError(f"{game_name} uses online anti-cheat protection.")

    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        raise SafetyViolationError("Could not resolve a safe backup folder for mod profiles.")
    game_profiles_dir = _join_remote_path(env.backup_root, "ModProfiles", game_key)

    py = _REMOTE_MOD_PRELUDE + r"""
import datetime, errno, json, os, posixpath, shutil, stat, sys

mod_dir = %s
install_dir = %s
profiles_dir = %s
profile_name = %s
game_id = %s
game_name = %s
adapter = %s
dry_run = %s

ignored_names = {"__macosx", ".ds_store", "thumbs.db", "desktop.ini", ".ally_companion_mods"}
if adapter == "hollow-knight":
    ignored_names.add("disabled")
structural_dirs = {"r6", "bin", "red4ext", "engine", "mods", "archive", "pc", "mod", "bepinex", "plugins", "config", "patchers", "core"}

def _safe_islink(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _safe_listdir_set(p):
    return set(os.listdir(p)) if os.path.isdir(p) else set()

def _prune_empty_parents(base_root, leaf_file):
    if not base_root:
        return
    base_abs = os.path.normcase(os.path.abspath(base_root))
    cur = os.path.dirname(os.path.abspath(leaf_file))
    while cur and os.path.normcase(cur) != base_abs:
        try:
            if os.path.commonpath([base_abs, os.path.normcase(cur)]) != base_abs:
                break
        except ValueError:
            break
        if os.path.basename(cur).lower() in structural_dirs:
            try:
                if not os.listdir(cur):
                    os.rmdir(cur)
            except OSError:
                break
        else:
            try:
                if os.path.isdir(cur) and not _safe_islink(cur) and not os.listdir(cur):
                    os.rmdir(cur)
                else:
                    break
            except OSError:
                break
        nxt = os.path.dirname(cur)
        if nxt == cur:
            break
        cur = nxt

profile_path = os.path.join(profiles_dir, f"{profile_name}.json")
if not os.path.isfile(profile_path):
    print(json.dumps({"ok": False, "error": f"Mod profile not found: {profile_name}"}))
    sys.exit(1)

with open(profile_path, "r", encoding="utf-8") as fh:
    target_prof = json.loads(fh.read())

wanted_enabled = set(target_prof.get("enabled_mods") or [])
wanted_disabled = set(target_prof.get("disabled_mods") or [])

tracked_map = {}
tracked_enabled = set()
tracked_disabled = set()
claimed_mod_dir_names = set()
norm_mod_dir = os.path.normcase(os.path.abspath(mod_dir)) if mod_dir else ""
seen_bases = set()
for base_root in (install_dir, mod_dir):
    if not base_root or not os.path.isdir(base_root):
        continue
    nb = os.path.normcase(os.path.abspath(base_root))
    if nb in seen_bases:
        continue
    seen_bases.add(nb)
    t_dir = os.path.join(base_root, ".ally_companion_mods")
    if not os.path.isdir(t_dir) or _safe_islink(t_dir):
        continue
    for fn in sorted(_safe_listdir_set(t_dir)):
        if not fn.lower().endswith(".json"):
            continue
        fp = os.path.join(t_dir, fn)
        if not os.path.isfile(fp) or _safe_islink(fp):
            continue
        try:
            with open(fp, "r", encoding="utf-8") as tfh:
                meta = json.loads(tfh.read(262144))
        except (OSError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        m_name = str(meta.get("mod_name") or "").strip()
        m_en = bool(meta.get("enabled", True))
        raw_files = meta.get("files") if isinstance(meta.get("files"), list) else []
        if not m_name or not raw_files or m_name in tracked_map:
            continue
        dis_stage = os.path.join(t_dir, ".disabled", m_name)
        base_abs = os.path.abspath(base_root)
        valid_pairs = []
        any_present = False
        for rf in raw_files:
            norm_rf = posixpath.normpath(str(rf).replace("\\", "/").strip("/"))
            segs = [s for s in norm_rf.split("/") if s]
            if not segs or ".." in segs or norm_rf.startswith("../"):
                continue
            live_fp = os.path.abspath(os.path.join(base_root, *segs))
            if os.path.commonpath([base_abs, live_fp]) != base_abs or live_fp == base_abs:
                continue
            dis_fp = os.path.abspath(os.path.join(dis_stage, *segs))
            valid_pairs.append((live_fp, dis_fp))
            chk_fp = live_fp if m_en else dis_fp
            if os.path.isfile(chk_fp) and not _safe_islink(chk_fp):
                any_present = True
            if norm_mod_dir:
                try:
                    nl = os.path.normcase(live_fp)
                    if os.path.commonpath([norm_mod_dir, nl]) == norm_mod_dir and nl != norm_mod_dir:
                        top_e = os.path.relpath(live_fp, mod_dir).replace("\\", "/").split("/", 1)[0].strip().lower()
                        if top_e:
                            claimed_mod_dir_names.add(top_e)
                except ValueError:
                    pass
        if any_present and valid_pairs:
            tracked_map[m_name] = (base_root, t_dir, fp, meta, dis_stage, valid_pairs)
            if m_en:
                tracked_enabled.add(m_name)
            else:
                tracked_disabled.add(m_name)

def _filter_set(items):
    out = set()
    for n in items:
        nl = n.lower()
        if nl in ignored_names or nl in claimed_mod_dir_names or n.startswith("."):
            continue
        if adapter == "bg3" and nl == "info.json":
            continue
        out.add(n)
    return out

dis_dir = mod_dir + ".disabled"
cur_enabled = tracked_enabled | _filter_set(_safe_listdir_set(mod_dir))
cur_disabled = tracked_disabled | _filter_set(_safe_listdir_set(dis_dir))

to_disable = sorted(m for m in cur_enabled if m in wanted_disabled or (wanted_enabled and m not in wanted_enabled))
to_enable = sorted(m for m in cur_disabled if m in wanted_enabled)

# A mod that exists in both places cannot be moved without overwriting one copy, so it is left alone.
skipped = []
for names, src_dir, dst_dir in ((to_disable, mod_dir, dis_dir), (to_enable, dis_dir, mod_dir)):
    for m in list(names):
        if m not in tracked_map and os.path.lexists(os.path.join(dst_dir, m)):
            names.remove(m)
            skipped.append({"mod": m, "reason": f"It is in both {src_dir} and {dst_dir}. Remove one copy first."})
missing_mods = sorted(m for m in wanted_enabled if m not in cur_enabled and m not in cur_disabled)

if dry_run:
    print(json.dumps({
        "ok": True,
        "dry_run": True,
        "skipped_mods": skipped,
        "missing_mods": missing_mods,
        "profile_name": profile_name,
        "to_enable": to_enable,
        "to_disable": to_disable,
    }))
    sys.exit(0)

stamp = datetime.datetime.now().astimezone().strftime("%%Y%%m%%d_%%H%%M%%S")
pre_name = f"pre_switch_{stamp}"
idx = 1
while os.path.exists(os.path.join(profiles_dir, f"{pre_name}.json")):
    pre_name = f"pre_switch_{stamp}_{idx}"
    idx += 1

pre_payload = {
    "profile_name": pre_name,
    "game_id": game_id,
    "game_name": game_name,
    "adapter": adapter,
    "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "enabled_mods": sorted(cur_enabled),
    "disabled_mods": sorted(cur_disabled),
}
_write_json_atomic(os.path.join(profiles_dir, f"{pre_name}.json"), pre_payload)

journal = []
asides = []
current = ""
try:
    for enable, names in ((False, to_disable), (True, to_enable)):
        for current in names:
            if current in tracked_map:
                _base, _t_dir, t_fp, t_meta, _stage, pairs = tracked_map[current]
                _toggle_tracked_mod(t_fp, t_meta, pairs, enable, journal, asides)
                continue
            src = os.path.join(dis_dir if enable else mod_dir, current)
            dst = os.path.join(mod_dir if enable else dis_dir, current)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            _move_item(src, dst)
            journal.append(("move", src, dst))
    for step in journal:
        if step[0] == "move" and not os.path.lexists(step[2]):
            raise RuntimeError(f"{step[2]} is missing after the switch.")
except Exception as exc:
    print(json.dumps({
        "ok": False,
        "error": f"The profile was not applied because {current} could not be switched: {exc} "
                 f"{_undo_note(_undo_journal(journal))} The previous state is also saved as the profile {pre_name}.",
        "pre_switch_profile": pre_name,
    }))
    sys.exit(1)

for aside in asides:
    try:
        _force_unlink(aside)
    except OSError:
        pass
for m in to_disable + to_enable:
    if m in tracked_map:
        base_root, _t_dir, _t_fp, _t_meta, dis_stage, pairs = tracked_map[m]
        if m in to_enable:
            _remove_empty_dirs(dis_stage)
        else:
            for l_fp, _d_fp in pairs:
                _prune_empty_parents(base_root, l_fp)

print(json.dumps({
    "ok": True,
    "dry_run": False,
    "profile_name": profile_name,
    "pre_switch_profile": pre_name,
    "enabled": to_enable,
    "disabled": to_disable,
    "skipped_mods": skipped,
    "missing_mods": missing_mods,
    "partial": bool(skipped or missing_mods),
}))
""" % (  # noqa: UP031
        json.dumps(remote_mod_dir),
        json.dumps(clean_install_dir),
        json.dumps(game_profiles_dir),
        json.dumps(safe_profile),
        json.dumps(game_id),
        json.dumps(game_name),
        json.dumps(clean_adapter),
        repr(bool(dry_run)),
    )

    if dry_run:
        res = transport.run_python(py, timeout=timeout)
        return parse_remote_json_result(res, "Failed applying mod profile.", require_ok=True)
    return _run_mod_change(
        transport,
        py,
        operation="mods.profile",
        action="profile change",
        error_default="Failed applying mod profile.",
        timeout=timeout,
    )
