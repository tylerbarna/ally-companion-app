"""Handheld screenshots and gameplay clips discovery, inline previews, and verified local export."""

from __future__ import annotations

import base64
import binascii
import contextlib
import json
import os
import re
import shutil
import threading
import time
import unicodedata
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path, PureWindowsPath
from typing import Any

from ally_companion.config import load_config
from ally_companion.jobs import JobCancelledError
from ally_companion.safety import (
    WINDOWS_RESERVED_NAMES,
    SafetyViolationError,
    json_int,
    sha256_file,
    validate_single_folder_name,
)
from ally_companion.transport.base import (
    DEFAULT_TRANSFER_CHUNK_SIZE,
    HandheldTransport,
    notify_transfer_progress,
)

IMAGE_MIME_TYPES: dict[str, str] = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}

VIDEO_MIME_TYPES: dict[str, str] = {
    ".mp4": "video/mp4",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
}

ALL_MEDIA_MIME_TYPES: dict[str, str] = {
    **IMAGE_MIME_TYPES,
    **VIDEO_MIME_TYPES,
}

DEFAULT_THUMBNAIL_MAX_BYTES = 10 * 1024 * 1024  # 10 MiB inline image preview ceiling
FULL_IMAGE_MAX_BYTES = 40 * 1024 * 1024  # one opened screenshot; a 4K PNG can pass the preview ceiling
DOWNLOADS_AT_ONCE = 4  # most of the time for one screenshot is the connection, not the picture
EVERY_CAPTURE = 1_000_000
PREVIEW_WIDTH = 560
PREVIEW_BATCH_MAX = 24
_MEDIA_ID_RE = re.compile(r"^med_[0-9a-f]{20}$")


def to_win32_extended_path(raw_path: str, *, os_name: str | None = None) -> str:
    """Convert an absolute Windows path to ``\\\\?\\`` extended-length form when running on Win32."""
    eff_os = os.name if os_name is None else os_name
    cleaned = (raw_path or "").strip()
    if eff_os != "nt" or not cleaned:
        return cleaned
    abs_p = os.path.abspath(cleaned)
    if abs_p.startswith("\\\\?\\"):
        return abs_p
    if abs_p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + abs_p[2:]
    return "\\\\?\\" + abs_p


def strip_win32_extended_path(raw_path: str) -> str:
    """Strip a ``\\\\?\\`` or ``\\\\?\\UNC\\`` prefix to return a standard Windows path."""
    cleaned = (raw_path or "").strip()
    if cleaned[:8].upper() == "\\\\?\\UNC\\":
        return "\\\\" + cleaned[8:]
    if cleaned.startswith("\\\\?\\"):
        return cleaned[4:]
    return cleaned


def sanitize_media_folder_name(raw_label: str, fallback: str = "Handheld Media") -> str:
    """Convert a game title or media source label into a safe single directory name."""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', " ", (raw_label or "").strip())
    cleaned = re.sub(r"\s+", " ", cleaned).strip(" .")
    if not cleaned or cleaned in (".", ".."):
        cleaned = fallback
    cleaned = cleaned[:80].rstrip(" .") or fallback
    stem = cleaned.split(".", 1)[0].upper()
    if stem in WINDOWS_RESERVED_NAMES:
        cleaned = f"{cleaned}_Media"
    return validate_single_folder_name(cleaned, "export folder name")


_EXPORT_HOME_FOLDERS = ("Pictures", "Videos", "Movies", "Downloads", "Documents")
_BLOCKED_EXPORT_PARTS = frozenset({
    "library",
    "appdata",
    "application data",
    "startup",
    "start menu",
    "launchagents",
    "launchdaemons",
})


def _allowed_export_roots(extra_roots: Iterable[str | Path]) -> list[Path]:
    home = Path.home()
    roots = [home / name for name in _EXPORT_HOME_FOLDERS]
    for env_name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
        one_drive = os.environ.get(env_name, "").strip()
        if one_drive:
            roots.extend(Path(one_drive) / name for name in _EXPORT_HOME_FOLDERS)
    configured = load_config().data_root.strip()
    for raw in (configured, *extra_roots):
        cand = Path(raw).expanduser() if str(raw).strip() else None
        if cand is not None and cand.is_absolute() and len(cand.parts) > 1:
            roots.append(cand)
    return roots


def validate_media_export_dir(raw_dest: str | Path, *, extra_roots: Iterable[str | Path] = ()) -> Path:
    """Return a safe export folder: inside a personal media folder or the configured data root, never hidden."""
    dest = Path(raw_dest).expanduser()
    if ".." in dest.parts:
        raise SafetyViolationError(f"Path traversal ('..') is blocked in dest_dir: {raw_dest}")
    if dest.exists() and (dest.is_symlink() or not dest.is_dir()):
        raise SafetyViolationError(f"dest_dir must be a regular directory: {raw_dest}")
    if not dest.is_absolute():
        raise SafetyViolationError(f"dest_dir must be a full path: {raw_dest}")
    resolved = dest.resolve()
    for root in _allowed_export_roots(extra_roots):
        resolved_root = root.resolve()
        if resolved != resolved_root and resolved_root not in resolved.parents:
            continue
        inner = resolved.relative_to(resolved_root).parts
        if any(part.startswith(".") or part.strip().lower() in _BLOCKED_EXPORT_PARTS for part in inner):
            break
        return dest
    raise SafetyViolationError(
        "Captures can only be saved inside your Pictures, Videos, Movies, Downloads, or Documents folder, "
        f"or the configured data folder: {raw_dest}"
    )


def _validate_media_filename(raw_name: Any) -> str:
    name = validate_single_folder_name(str(raw_name or ""), "media filename")
    if name.startswith(".") or Path(name).suffix.lower() not in ALL_MEDIA_MIME_TYPES:
        raise SafetyViolationError(f"Handheld returned a file that is not a screenshot or clip: {name!r}")
    return name


def _normalize_media_kind(kind: str) -> str:
    clean = (kind or "all").strip().lower()
    if clean in ("all", ""):
        return "all"
    if clean in ("screenshot", "screenshots", "image", "images"):
        return "screenshot"
    if clean in ("clip", "clips", "video", "videos"):
        return "clip"
    raise SafetyViolationError(
        f"Unsupported media kind {kind!r}. Expected 'all', 'screenshot', or 'clip'."
    )


def _assert_no_path_traversal(raw_path: str, label: str = "media path") -> str:
    cleaned = (raw_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise SafetyViolationError(f"Invalid {label}: {raw_path!r}")
    if ".." in PureWindowsPath(cleaned).parts or ".." in Path(cleaned).parts:
        raise SafetyViolationError(f"Path traversal ('..') is blocked in {label}: {raw_path}")
    return cleaned


_MEDIA_DISCOVERY_REMOTE_CORE = r"""
import base64, datetime, hashlib, json, os, re, sys
try:
    import winreg
except ImportError:
    winreg = None

IMAGE_EXTS = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}
GAMEBAR_EXTS = {
    ".mp4": "video/mp4",
    ".mkv": "video/x-matroska",
    ".webm": "video/webm",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
}

def _ext_path(p):
    if os.name != "nt" or not p:
        return p
    ap = os.path.abspath(p)
    if ap.startswith("\\\\?\\"):
        return ap
    if ap.startswith("\\\\"):
        return "\\\\?\\UNC\\" + ap[2:]
    return "\\\\?\\" + ap

def _strip_ext_path(p):
    if not p:
        return ""
    if p[:8].upper() == "\\\\?\\UNC\\":
        return "\\\\" + p[8:]
    if p.startswith("\\\\?\\"):
        return p[4:]
    return p

def _is_reparse_or_link(p):
    if not p:
        return False
    try:
        ep = _ext_path(p)
        if os.path.islink(ep) or os.path.islink(p):
            return True
        st = os.lstat(ep)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _safe_isdir(p):
    if not p:
        return False
    try:
        return os.path.isdir(_ext_path(p)) and not _is_reparse_or_link(p)
    except OSError:
        return False

def _safe_isfile(p):
    if not p:
        return False
    try:
        return os.path.isfile(_ext_path(p)) and not _is_reparse_or_link(p)
    except OSError:
        return False

def _expand_shell_path(raw_val):
    if not raw_val:
        return ""
    env_ci = {k.upper(): v for k, v in os.environ.items()}
    expanded = re.sub(
        r"%([A-Za-z0-9_]+)%",
        lambda m: env_ci.get(m.group(1).upper(), m.group(0)),
        str(raw_val).strip(),
    )
    expanded = os.path.expandvars(expanded)
    if "%" in expanded:
        return ""
    if os.name != "nt" and expanded.startswith("/"):
        expanded = expanded.replace("\\", "/")
    return os.path.normpath(expanded)

def _read_user_shell_folders():
    out = {}
    env_override = os.environ.get("ALLY_USER_SHELL_FOLDERS_JSON", "").strip()
    if env_override:
        try:
            parsed = json.loads(env_override)
            if isinstance(parsed, dict):
                for k, v in parsed.items():
                    out[str(k)] = str(v or "")
        except ValueError:
            pass
    if winreg:
        sub = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
                idx = 0
                while True:
                    try:
                        vname, vval, _ = winreg.EnumValue(k, idx)
                        idx += 1
                        if vname and vval:
                            out[str(vname)] = str(vval)
                    except OSError:
                        break
        except OSError:
            pass
    return out

def _find_steam_root():
    env_steam = os.environ.get("ALLY_STEAM_PATH", "").strip()
    if env_steam and _safe_isdir(env_steam):
        return os.path.normpath(env_steam)
    if winreg:
        for hive, sub in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam"),
        ):
            for vname in ("InstallPath", "SteamPath"):
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        val, _ = winreg.QueryValueEx(k, vname)
                        if val and _safe_isdir(str(val)):
                            return os.path.normpath(str(val))
                except OSError:
                    continue
    for cand in (r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"):
        if _safe_isdir(cand):
            return os.path.normpath(cand)
    up = os.environ.get("USERPROFILE", "").strip()
    if up and up.startswith("/"):
        posix_steam = os.path.join(up, "Steam")
        if _safe_isdir(posix_steam):
            return os.path.normpath(posix_steam)
    return ""

def _collect_steam_app_names(steam_root):
    app_names = {}
    if not steam_root:
        return app_names
    libs = [steam_root]
    seen = {os.path.normcase(os.path.realpath(_ext_path(steam_root)))}
    vdf_p = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
    if _safe_isfile(vdf_p):
        try:
            with open(_ext_path(vdf_p), "r", encoding="utf-8", errors="replace") as fh:
                txt = fh.read()
            for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
                cand = m.group(1).replace("\\\\", "\\")
                if os.name != "nt" and cand.startswith("/"):
                    cand = cand.replace("\\", "/")
                cand = os.path.normpath(cand)
                if _safe_isdir(cand):
                    rk = os.path.normcase(os.path.realpath(_ext_path(cand)))
                    if rk not in seen:
                        seen.add(rk)
                        libs.append(cand)
        except OSError:
            pass
    sec_drive = os.environ.get("ALLY_SECONDARY_DRIVE", "D:\\" if os.name == "nt" else "").strip()
    if sec_drive:
        sd_lib = os.path.join(sec_drive, "SteamLibrary")
        if _safe_isdir(sd_lib):
            rk = os.path.normcase(os.path.realpath(_ext_path(sd_lib)))
            if rk not in seen:
                seen.add(rk)
                libs.append(sd_lib)

    for lib in libs:
        sa = os.path.join(lib, "steamapps")
        if not _safe_isdir(sa):
            continue
        try:
            with os.scandir(_ext_path(sa)) as it:
                for ent in it:
                    if not (ent.name.startswith("appmanifest_") and ent.name.endswith(".acf")):
                        continue
                    acf_p = os.path.join(sa, ent.name)
                    if not _safe_isfile(acf_p):
                        continue
                    try:
                        with open(_ext_path(acf_p), "r", encoding="utf-8", errors="replace") as afh:
                            atxt = afh.read()
                    except OSError:
                        continue
                    appid_m = re.search(r'"appid"\s+"(\d+)"', atxt)
                    name_m = re.search(r'"name"\s+"([^"]+)"', atxt)
                    if appid_m and name_m:
                        aid = appid_m.group(1).strip()
                        gname = name_m.group(1).strip()
                        if aid and gname and aid not in app_names:
                            app_names[aid] = gname
        except OSError:
            continue
    return app_names

def _has_reparse_between(root_dir, target_p):
    norm_root = os.path.normcase(os.path.abspath(_strip_ext_path(root_dir)))
    cur = os.path.abspath(_strip_ext_path(target_p))
    while cur:
        if _is_reparse_or_link(cur):
            return True
        if os.path.normcase(cur) == norm_root:
            break
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent
    return False

def _is_contained_in_real_root(real_root, candidate_p):
    try:
        raw_cand = os.path.realpath(_ext_path(candidate_p))
        real_cand = os.path.normcase(_strip_ext_path(raw_cand))
        clean_root = os.path.normcase(_strip_ext_path(real_root))
        return os.path.commonpath([clean_root, real_cand]) == clean_root
    except (OSError, ValueError):
        return False

def _discover_canonical_media_roots():
    roots = []
    seen_keys = set()

    def _add_root(source, path, allowed_exts, game_name="", appid="", source_label="", export_folder="", max_depth=1):
        if not path or not _safe_isdir(path):
            return
        clean_p = os.path.normpath(_strip_ext_path(path))
        if _is_reparse_or_link(clean_p):
            return
        try:
            real_p = os.path.normcase(_strip_ext_path(os.path.realpath(_ext_path(clean_p))))
        except OSError:
            return
        dedup_k = (source, real_p)
        if dedup_k in seen_keys:
            return
        seen_keys.add(dedup_k)
        roots.append({
            "source": source,
            "path": clean_p,
            "real_path": real_p,
            "allowed_exts": allowed_exts,
            "game_name": game_name,
            "appid": appid,
            "source_label": source_label,
            "export_folder": export_folder,
            "max_depth": max_depth,
        })

    steam_root = _find_steam_root()
    app_names = _collect_steam_app_names(steam_root)
    if steam_root:
        userdata_dir = os.path.join(steam_root, "userdata")
        if _safe_isdir(userdata_dir):
            real_ud = os.path.normcase(_strip_ext_path(os.path.realpath(_ext_path(userdata_dir))))
            try:
                with os.scandir(_ext_path(userdata_dir)) as uid_it:
                    uid_entries = sorted(uid_it, key=lambda e: e.name)
            except OSError:
                uid_entries = []
            for uid_ent in uid_entries:
                uid_dir = os.path.join(userdata_dir, uid_ent.name)
                if not re.fullmatch(r"\d+", uid_ent.name) or not _safe_isdir(uid_dir):
                    continue
                remote_760 = os.path.join(uid_dir, "760", "remote")
                if not _safe_isdir(remote_760) or _has_reparse_between(userdata_dir, remote_760):
                    continue
                if not _is_contained_in_real_root(real_ud, remote_760):
                    continue
                try:
                    with os.scandir(_ext_path(remote_760)) as app_it:
                        app_entries = sorted(app_it, key=lambda e: e.name)
                except OSError:
                    app_entries = []
                for app_ent in app_entries:
                    appid = app_ent.name.strip()
                    if not re.fullmatch(r"\d+", appid):
                        continue
                    shots_dir = os.path.join(remote_760, appid, "screenshots")
                    if not _safe_isdir(shots_dir) or _has_reparse_between(remote_760, shots_dir):
                        continue
                    if not _is_contained_in_real_root(real_ud, shots_dir):
                        continue
                    title = app_names.get(appid, f"Steam App {appid}")
                    _add_root(
                        "steam",
                        shots_dir,
                        IMAGE_EXTS,
                        game_name=title,
                        appid=appid,
                        source_label=f"Steam — {title}",
                        export_folder=title,
                        max_depth=0,
                    )

    shell_folders = _read_user_shell_folders()
    up = os.environ.get("USERPROFILE", "").strip()
    sec_drive = os.environ.get("ALLY_SECONDARY_DRIVE", "D:\\" if os.name == "nt" else "").strip()

    win_shot_candidates = []
    guid_shots = _expand_shell_path(shell_folders.get("{B7BEDE81-DF94-4682-A7D8-57A52620B86F}", ""))
    if guid_shots:
        win_shot_candidates.append(guid_shots)
    my_pics = _expand_shell_path(shell_folders.get("My Pictures", ""))
    if my_pics:
        win_shot_candidates.append(os.path.join(my_pics, "Screenshots"))
    if up:
        win_shot_candidates.append(os.path.join(up, "Pictures", "Screenshots"))
        win_shot_candidates.append(os.path.join(up, "OneDrive", "Pictures", "Screenshots"))
    for od_var in ("OneDrive", "OneDriveConsumer"):
        od_val = os.environ.get(od_var, "").strip()
        if od_val:
            win_shot_candidates.append(os.path.join(od_val, "Pictures", "Screenshots"))
    if sec_drive:
        win_shot_candidates.append(os.path.join(sec_drive, "Screenshots"))

    for cand in win_shot_candidates:
        is_od = "onedrive" in cand.lower()
        lbl = "OneDrive Screenshots" if is_od else "Windows Screenshots"
        _add_root(
            "windows_screenshots",
            cand,
            IMAGE_EXTS,
            game_name="",
            source_label=lbl,
            export_folder="Windows Screenshots",
            max_depth=1,
        )

    cap_candidates = []
    guid_caps = _expand_shell_path(shell_folders.get("{EDC0FE71-98D8-4F4A-B920-C8DC133CB165}", ""))
    if guid_caps:
        cap_candidates.append(guid_caps)
    my_vids = _expand_shell_path(shell_folders.get("My Video", ""))
    if my_vids:
        cap_candidates.append(os.path.join(my_vids, "Captures"))
    if up:
        cap_candidates.append(os.path.join(up, "Videos", "Captures"))
        cap_candidates.append(os.path.join(up, "OneDrive", "Videos", "Captures"))
    if sec_drive:
        cap_candidates.append(os.path.join(sec_drive, "Captures"))

    for cand in cap_candidates:
        _add_root(
            "game_bar",
            cand,
            GAMEBAR_EXTS,
            game_name="",
            source_label="Xbox Game Bar Captures",
            export_folder="Xbox Game Bar",
            max_depth=1,
        )

    return roots

# Game Bar puts everything in one folder and names files "<game> <date> <time>".
_GAMEBAR_STAMP = re.compile(
    r"^(.+?)\s+\d{1,4}[-_.]\d{1,2}[-_.]\d{1,4}\s+\d{1,2}[-_.]\d{2}[-_.]\d{2}(?:\s*[^\s\d()]{1,5})?(?:\s*\(\d+\))?$"
)
_ENGINE_SUFFIX = re.compile(r"\s*\((?:32|64)-bit[^)]*\)\s*$", re.IGNORECASE)

def _game_from_gamebar_name(filename):
    found = _GAMEBAR_STAMP.match(os.path.splitext(filename)[0].strip())
    return _ENGINE_SUFFIX.sub("", found.group(1)).strip()[:120] if found else ""

def _compute_media_id(source, clean_full_path):
    norm_for_id = os.path.normcase(os.path.normpath(_strip_ext_path(clean_full_path)))
    digest = hashlib.sha256(f"{source}|{norm_for_id}".encode("utf-8")).hexdigest()[:20]
    return "med_" + digest

def _scan_all_media_items(roots):
    items = []
    seen_real_files = set()

    for root in roots:
        base_dir = root["path"]
        real_root = root["real_path"]
        allowed_exts = root["allowed_exts"]
        max_depth = int(root.get("max_depth", 0))

        queue = [(base_dir, 0)]
        while queue:
            cur_dir, depth = queue.pop(0)
            if _is_reparse_or_link(cur_dir) or not _is_contained_in_real_root(real_root, cur_dir):
                continue
            try:
                scandir_it = os.scandir(_ext_path(cur_dir))
            except OSError:
                continue
            with scandir_it as it:
                for entry in it:
                    name = entry.name
                    if not name or name.startswith("."):
                        continue
                    child_clean = os.path.join(cur_dir, name)
                    if _is_reparse_or_link(child_clean):
                        continue
                    if not _is_contained_in_real_root(real_root, child_clean):
                        continue
                    try:
                        ep_child = _ext_path(child_clean)
                        st = os.lstat(ep_child)
                    except OSError:
                        continue
                    if getattr(st, "st_file_attributes", 0) & 0x400:
                        continue
                    try:
                        is_dir = entry.is_dir(follow_symlinks=False)
                        is_file = entry.is_file(follow_symlinks=False)
                    except OSError:
                        continue

                    if is_dir:
                        if depth < max_depth and name.lower() not in ("thumbnails", ".thumbnails"):
                            queue.append((child_clean, depth + 1))
                        continue
                    if not is_file:
                        continue

                    ext = os.path.splitext(name)[1].lower()
                    if ext not in allowed_exts:
                        continue

                    try:
                        real_f = os.path.normcase(_strip_ext_path(os.path.realpath(_ext_path(child_clean))))
                    except OSError:
                        continue
                    if real_f in seen_real_files:
                        continue
                    seen_real_files.add(real_f)

                    size_b = max(0, int(st.st_size))
                    mtime = float(st.st_mtime)
                    try:
                        iso_ts = (
                            datetime.datetime.fromtimestamp(mtime, tz=datetime.timezone.utc)
                            .astimezone()
                            .isoformat(timespec="seconds")
                        )
                    except (OSError, OverflowError, ValueError):
                        tz_now = datetime.datetime.now().astimezone().tzinfo or datetime.timezone.utc
                        iso_ts = (
                            datetime.datetime.fromtimestamp(mtime, tz=datetime.timezone.utc)
                            .astimezone(tz_now)
                            .isoformat(timespec="seconds")
                        )
                    mime = allowed_exts[ext]
                    item_kind = "clip" if mime.startswith("video/") else "screenshot"
                    clean_remote = os.path.normpath(_strip_ext_path(child_clean))
                    med_id = _compute_media_id(root["source"], clean_remote)
                    game_name = root["game_name"]
                    if not game_name and root["source"] == "game_bar":
                        game_name = _game_from_gamebar_name(name)
                    disp_title = game_name or root["source_label"]

                    items.append({
                        "media_id": med_id,
                        "source": root["source"],
                        "source_label": root["source_label"],
                        "game_name": game_name,
                        "appid": root["appid"],
                        "title": disp_title,
                        "export_folder": root["export_folder"],
                        "filename": name,
                        "kind": item_kind,
                        "extension": ext,
                        "mime_type": mime,
                        "size_bytes": size_b,
                        "captured_at": iso_ts,
                        "_mtime": mtime,
                        "remote_path": clean_remote,
                    })

    items.sort(key=lambda x: (float(x["_mtime"]), x["filename"].lower()), reverse=True)
    return items
"""


_STEAM_USERDATA_UID_RE = re.compile(
    r"([\\/]+)userdata([\\/]+)\d+([\\/]+)",
    re.IGNORECASE,
)


def redact_steam_userdata_path(path_str: str) -> str:
    """Replace numeric Steam ``userdata/<digits>/`` segments with ``userdata/<uid>/``."""
    if not path_str:
        return path_str
    return _STEAM_USERDATA_UID_RE.sub(r"\1userdata\2<uid>\3", path_str)


def list_handheld_media(
    transport: HandheldTransport,
    *,
    limit: int = 60,
    kind: str = "all",
    include_remote_paths: bool = True,
    timeout: int = 25,
) -> dict[str, Any]:
    """Scan Steam screenshots, Windows/OneDrive screenshots, and Xbox Game Bar clips in one call.

    Resolves Steam ``<appid>`` folders to game titles via ``appmanifest_<appid>.acf``, strips
    Steam ``<uid>`` values from user-facing labels, and sorts items newest-first with local
    timezone ISO timestamps.
    """
    norm_kind = _normalize_media_kind(kind)
    eff_limit = max(1, min(1000, int(limit)))

    py = (
        _MEDIA_DISCOVERY_REMOTE_CORE
        + f"\nfilter_kind = {json.dumps(norm_kind)}\n"
        + f"max_items = {eff_limit}\n"
        + f"include_paths = {bool(include_remote_paths)!r}\n"
        + r"""
roots = _discover_canonical_media_roots()
all_items = _scan_all_media_items(roots)

if filter_kind != "all":
    filtered = [it for it in all_items if it["kind"] == filter_kind]
else:
    filtered = all_items

total_count = len(filtered)
total_bytes = sum(int(it["size_bytes"]) for it in filtered)
screenshot_count = sum(1 for it in filtered if it["kind"] == "screenshot")
clip_count = sum(1 for it in filtered if it["kind"] == "clip")

by_source = {}
for it in filtered:
    src = it["source"]
    rec = by_source.setdefault(src, {"count": 0, "bytes": 0})
    rec["count"] += 1
    rec["bytes"] += int(it["size_bytes"])

top_items = []
for it in filtered[:max_items]:
    out_it = {k: v for k, v in it.items() if k != "_mtime"}
    if not include_paths:
        out_it.pop("remote_path", None)
    top_items.append(out_it)

sources_summary = []
seen_summary = set()
for r in roots:
    if r["source"] == "steam":
        label = f"Steam — {r['game_name']}" if r["game_name"] else "Steam Screenshots"
        key = ("steam", r["appid"])
    else:
        label = r["source_label"]
        key = (r["source"], r["source_label"])
    if key not in seen_summary:
        seen_summary.add(key)
        sources_summary.append({
            "source": r["source"],
            "label": label,
            "game_name": r["game_name"],
            "appid": r["appid"],
        })

print(json.dumps({
    "ok": True,
    "kind": filter_kind,
    "limit": max_items,
    "total_count": total_count,
    "total_bytes": total_bytes,
    "screenshot_count": screenshot_count,
    "clip_count": clip_count,
    "by_source": by_source,
    "sources": sources_summary,
    "items": top_items,
}))
"""
    )

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        raise SafetyViolationError(
            (res.stderr or "Could not scan screenshots and clips on the handheld.").strip()
        )
    try:
        parsed = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise SafetyViolationError("The handheld did not send a list of captures this app understands. Choose Refresh.") from exc
    if not isinstance(parsed, dict) or not parsed.get("ok"):
        raise SafetyViolationError(
            str((parsed.get("error") if isinstance(parsed, dict) else "") or "Handheld media scan failed.")
        )
    for key in ("total_count", "total_bytes", "screenshot_count", "clip_count"):
        json_int(parsed.get(key), key)
    listed = parsed.get("items")
    if not isinstance(listed, list) or not all(isinstance(it, dict) for it in listed):
        raise SafetyViolationError("The handheld did not send a list of captures this app understands. Choose Refresh.")
    for it in listed:
        json_int(it.get("size_bytes"), "capture size")
    return parsed


def read_media_thumbnail_bytes(
    transport: HandheldTransport,
    *,
    remote_path: str,
    max_bytes: int = DEFAULT_THUMBNAIL_MAX_BYTES,
    timeout: int = 25,
) -> tuple[bytes, str]:
    """Read raw image bytes and MIME type after verifying ``realpath`` stays inside a canonical media root.

    Blocks path traversal, symlinks/junctions escaping media folders, oversized payloads, and
    non-image extensions.
    """
    clean_ref = (remote_path or "").strip()
    if not clean_ref or "\x00" in clean_ref:
        raise SafetyViolationError(f"Invalid media path: {remote_path!r}")
    eff_max = int(max_bytes)
    if eff_max <= 0:
        raise SafetyViolationError("max_bytes must be a positive integer.")

    is_media_id = bool(_MEDIA_ID_RE.fullmatch(clean_ref))
    if not is_media_id:
        _assert_no_path_traversal(clean_ref, "remote_path")
        ext = PureWindowsPath(clean_ref).suffix.lower() or Path(clean_ref).suffix.lower()
        if ext not in IMAGE_MIME_TYPES:
            raise SafetyViolationError(
                f"Inline thumbnail preview only allows image extensions ({', '.join(sorted(IMAGE_MIME_TYPES))}); "
                f"rejected {ext or '<no extension>'!r}."
            )

    py = (
        _MEDIA_DISCOVERY_REMOTE_CORE
        + f"\ntarget_ref = {json.dumps(clean_ref)}\n"
        + f"is_med_id = {is_media_id!r}\n"
        + f"cap_bytes = {eff_max}\n"
        + r"""
roots = _discover_canonical_media_roots()

if is_med_id:
    all_items = _scan_all_media_items(roots)
    matched_item = next((it for it in all_items if it["media_id"] == target_ref), None)
    if matched_item is None:
        print(json.dumps({"ok": False, "kind": "not_found", "error": "Requested media_id was not found."}))
        sys.exit(0)
    cand_path = matched_item["remote_path"]
else:
    cand_path = _strip_ext_path(target_ref)
    if os.name != "nt" and cand_path.startswith("/"):
        cand_path = os.path.normpath(cand_path)
    else:
        cand_path = os.path.normpath(cand_path)

ext = os.path.splitext(cand_path)[1].lower()
if ext not in IMAGE_EXTS:
    print(json.dumps({"ok": False, "kind": "safety", "error": f"Non-image extension blocked: {ext}"}))
    sys.exit(0)

if _is_reparse_or_link(cand_path):
    print(json.dumps({"ok": False, "kind": "safety", "error": "This picture is a link to another place, so it was not opened."}))
    sys.exit(0)

matched_roots = [r for r in roots if _is_contained_in_real_root(r["real_path"], cand_path)]
if not matched_roots:
    print(json.dumps({
        "ok": False,
        "kind": "safety",
        "error": "Requested path resolved outside allowlisted handheld media directories.",
    }))
    sys.exit(0)

safe_ancestors = any(not _has_reparse_between(r["path"], cand_path) for r in matched_roots)
if not safe_ancestors:
    print(json.dumps({
        "ok": False,
        "kind": "safety",
        "error": "This picture's folder is a link to another place, so it was not opened.",
    }))
    sys.exit(0)

ep = _ext_path(cand_path)
if not os.path.exists(ep):
    print(json.dumps({"ok": False, "kind": "not_found", "error": "Media file does not exist."}))
    sys.exit(0)
if not os.path.isfile(ep) or _is_reparse_or_link(cand_path):
    print(json.dumps({"ok": False, "kind": "safety", "error": "Target is not a regular image file."}))
    sys.exit(0)

def _clean_thumb_err(raw_msg):
    import re as _re
    s = str(raw_msg or "")
    s = _re.sub(r"(?i)(?:\\\\+\?\\+UNC\\+|//\?/UNC/)", r"\\\\", s)
    s = _re.sub(r"(?:\\\\+\?\\+|//\?/)", "", s)
    return _re.sub(r"(?i)(userdata[\\/]+)\d+([\\/]+)", r"\g<1><uid>\g<2>", s)

try:
    st = os.lstat(ep)
    if getattr(st, "st_file_attributes", 0) & 0x400:
        print(json.dumps({"ok": False, "kind": "safety", "error": "This picture is a link to another place, so it was not opened."}))
        sys.exit(0)
    fsize = int(st.st_size)
    if fsize > cap_bytes:
        print(json.dumps({
            "ok": False,
            "kind": "safety",
            "error": f"Image size ({fsize} bytes) exceeds thumbnail limit ({cap_bytes} bytes).",
        }))
        sys.exit(0)
    with open(ep, "rb") as fh:
        raw = fh.read(cap_bytes + 1)
    if len(raw) > cap_bytes:
        print(json.dumps({
            "ok": False,
            "kind": "safety",
            "error": f"This picture is too large to show here ({cap_bytes} bytes).",
        }))
        sys.exit(0)
except OSError as exc:
    print(json.dumps({"ok": False, "kind": "safety", "error": _clean_thumb_err(exc)}))
    sys.exit(0)

print(json.dumps({
    "ok": True,
    "mime_type": IMAGE_EXTS[ext],
    "data_b64": base64.b64encode(raw).decode("ascii"),
}))
"""
    )

    def _sanitize_thumb_err_host(raw_err: str) -> str:
        cleaned = re.sub(r"(?i)(?:\\\\+\?\\+UNC\\+|//\?/UNC/)", r"\\\\", str(raw_err or ""))
        cleaned = re.sub(r"(?:\\\\+\?\\+|//\?/)", "", cleaned)
        return redact_steam_userdata_path(cleaned)

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        raise SafetyViolationError(
            _sanitize_thumb_err_host((res.stderr or "Could not read media thumbnail from handheld.").strip())
        )
    try:
        parsed = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise SafetyViolationError("The handheld could not send this picture. Try again.") from exc

    if not isinstance(parsed, dict) or not parsed.get("ok"):
        err_msg = _sanitize_thumb_err_host(
            str((parsed.get("error") if isinstance(parsed, dict) else "") or "Thumbnail check failed.")
        )
        err_kind = str(parsed.get("kind") or "safety") if isinstance(parsed, dict) else "safety"
        if err_kind == "not_found":
            raise FileNotFoundError(err_msg)
        raise SafetyViolationError(err_msg)

    mime_type = str(parsed.get("mime_type") or "")
    if mime_type not in IMAGE_MIME_TYPES.values():
        raise SafetyViolationError(f"Unexpected thumbnail MIME type: {mime_type!r}")
    try:
        raw_bytes = base64.b64decode(str(parsed.get("data_b64") or "").encode("ascii"), validate=True)
    except (ValueError, binascii.Error) as exc:
        raise SafetyViolationError("Invalid base64 thumbnail data returned by handheld.") from exc
    if len(raw_bytes) > eff_max:
        raise SafetyViolationError(f"Thumbnail exceeded max_bytes ({eff_max}).")
    return raw_bytes, mime_type


_SMALL_JPEG_REMOTE = r"""
def _small_jpeg(raw, max_width):
    # A small JPEG of a picture, made by Windows itself (GDI+). None when that is not possible.
    if os.name != "nt":
        return None
    import ctypes as C
    P = C.c_void_p
    try:
        gdi, shl, ole, k32 = C.WinDLL("gdiplus"), C.WinDLL("shlwapi"), C.WinDLL("ole32"), C.WinDLL("kernel32")
    except (OSError, AttributeError):
        return None

    class Startup(C.Structure):
        _fields_ = [("version", C.c_uint32), ("callback", P), ("no_thread", C.c_int), ("no_codecs", C.c_int)]

    shl.SHCreateMemStream.restype = P
    shl.SHCreateMemStream.argtypes = [C.c_char_p, C.c_uint]
    ole.CreateStreamOnHGlobal.argtypes = [P, C.c_int, P]
    ole.GetHGlobalFromStream.argtypes = [P, P]
    k32.GlobalLock.restype = P
    k32.GlobalLock.argtypes = k32.GlobalUnlock.argtypes = k32.GlobalSize.argtypes = [P]
    k32.GlobalSize.restype = C.c_size_t

    def release(ptr):
        if ptr:
            vtable = C.cast(ptr, C.POINTER(C.POINTER(P))).contents
            C.WINFUNCTYPE(C.c_ulong, P)(vtable[2])(ptr)

    def ok(status):
        if status:
            raise OSError(f"GDI+ status {status}")

    token, src, out = C.c_size_t(), None, P()
    img, small, pen = P(), P(), P()
    try:
        ok(gdi.GdiplusStartup(C.byref(token), C.byref(Startup(1, None, 0, 0)), None))
        src = shl.SHCreateMemStream(raw, len(raw))
        ok(gdi.GdipCreateBitmapFromStream(P(src), C.byref(img)))
        w, h = C.c_uint(), C.c_uint()
        ok(gdi.GdipGetImageWidth(img, C.byref(w)))
        ok(gdi.GdipGetImageHeight(img, C.byref(h)))
        nw = max(1, min(max_width, w.value))
        nh = max(1, round(h.value * nw / max(1, w.value)))
        ok(gdi.GdipCreateBitmapFromScan0(nw, nh, 0, 0x21808, None, C.byref(small)))
        ok(gdi.GdipGetImageGraphicsContext(small, C.byref(pen)))
        gdi.GdipSetInterpolationMode(pen, 6)
        ok(gdi.GdipDrawImageRectI(pen, img, 0, 0, nw, nh))
        ok(ole.CreateStreamOnHGlobal(None, 1, C.byref(out)))
        jpeg = (C.c_ubyte * 16).from_buffer_copy(bytes.fromhex("01f47c55041ad3119a730000f81ef32e"))
        ok(gdi.GdipSaveImageToStream(small, out, C.byref(jpeg), None))
        mem = P()
        ok(ole.GetHGlobalFromStream(out, C.byref(mem)))
        size, at = k32.GlobalSize(mem), k32.GlobalLock(mem)
        try:
            data = C.string_at(at, size)
        finally:
            k32.GlobalUnlock(mem)
        return data[: data.rfind(b"\xff\xd9") + 2]
    except (OSError, ValueError):
        return None
    finally:
        if pen:
            gdi.GdipDeleteGraphics(pen)
        for bmp in (small, img):
            if bmp:
                gdi.GdipDisposeImage(bmp)
        release(src)
        release(out.value)
        if token.value:
            gdi.GdiplusShutdown(token)
"""


def read_media_previews(
    transport: HandheldTransport,
    media_ids: Iterable[str],
    *,
    timeout: int = 40,
) -> dict[str, str]:
    """Return small JPEGs, base64-encoded, for several screenshots in one trip to the handheld.

    The scan lists only regular files inside the capture folders, so an ID can never lead anywhere
    else. Pictures that Windows cannot shrink (WebP, say), clips and unknown IDs are left out.
    """
    wanted = list(dict.fromkeys(str(m) for m in media_ids))
    if not wanted or len(wanted) > PREVIEW_BATCH_MAX or not all(_MEDIA_ID_RE.fullmatch(m) for m in wanted):
        raise SafetyViolationError(f"Ask for 1 to {PREVIEW_BATCH_MAX} captures by their IDs.")
    py = (
        _MEDIA_DISCOVERY_REMOTE_CORE
        + _SMALL_JPEG_REMOTE
        + f"\nwanted = set({json.dumps(wanted)})\ncap_bytes = {FULL_IMAGE_MAX_BYTES}\nwidth = {PREVIEW_WIDTH}\n"
        + r"""
from concurrent.futures import ThreadPoolExecutor

def preview(item):
    try:
        with open(_ext_path(item["remote_path"]), "rb") as fh:
            raw = fh.read(cap_bytes + 1)
    except OSError:
        return None
    return _small_jpeg(raw, width) if len(raw) <= cap_bytes else None

items = [
    it for it in _scan_all_media_items(_discover_canonical_media_roots())
    if it["media_id"] in wanted and it["kind"] == "screenshot"
]
with ThreadPoolExecutor(4) as pool:
    made = list(pool.map(preview, items))
print(json.dumps({"ok": True, "previews": {
    it["media_id"]: base64.b64encode(jpg).decode("ascii") for it, jpg in zip(items, made) if jpg
}}))
"""
    )
    res = transport.run_python(py, timeout=timeout)
    try:
        parsed = json.loads(res.stdout) if res.ok else None
    except json.JSONDecodeError:
        parsed = None
    previews = parsed.get("previews") if isinstance(parsed, dict) else None
    if not isinstance(previews, dict):
        raise SafetyViolationError("Could not load previews from the handheld.")
    return {
        key: data
        for key, data in previews.items()
        if key in wanted and isinstance(data, str) and re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", data)
    }


def _name_key(path: Path) -> str:
    """The same text for names that most Mac and Windows disks treat as one file."""
    return unicodedata.normalize("NFC", str(path)).casefold()


def _download_captures(
    transport: HandheldTransport,
    wanted: list[tuple[dict[str, Any], Path]],
    *,
    progress: Any | None,
    chunk_size: int,
) -> tuple[list[dict[str, Any]], bool]:
    """Download and check several captures at once. Returns what was saved, and whether it was stopped.

    A file is kept only once its SHA-256 matches, so stopping or failing leaves whole files behind.
    """
    total = sum(int(item["size_bytes"]) for item, _ in wanted)
    received = [0] * len(wanted)
    saved: dict[int, dict[str, Any]] = {}
    guard = threading.Lock()
    halt = threading.Event()

    def halted() -> bool:
        asked = getattr(progress, "is_cancelled", None)
        return halt.is_set() or bool(callable(asked) and asked())

    def report(n: int, done: int) -> None:
        if halted():
            raise JobCancelledError("Stopped.")
        with guard:
            received[n] = max(0, int(done))
            notify_transfer_progress(progress, sum(received), total)

    def fetch(n: int) -> None:
        item, target = wanted[n]
        size, sha = int(item["size_bytes"]), str(item["sha256"]).strip().lower()
        remote = str(item.get("remote_path") or "").strip()

        def on_bytes(done: int, _total: int) -> None:
            report(n, done)

        on_bytes.is_cancelled = halted  # type: ignore[attr-defined]  # ends a transfer that has stalled
        report(n, 0)
        for attempt in (1, 2):
            try:
                out = transport.download_file(remote, target, chunk_size=chunk_size, progress_cb=on_bytes)
                break
            except (RuntimeError, OSError) as exc:
                if attempt == 2 or isinstance(exc, JobCancelledError) or halted():
                    raise
                time.sleep(1)
        if not target.is_file() or target.is_symlink():
            raise SafetyViolationError(f"Downloaded media file missing at destination: {target}")
        actual_sha, actual_size = sha256_file(target).lower(), int(target.stat().st_size)
        reported = str(out.get("sha256") or "").strip().lower()
        if not out.get("ok") or actual_size != size or actual_sha != sha or (reported and reported != sha):
            target.unlink(missing_ok=True)
            raise SafetyViolationError(f"{target.name} did not arrive complete, so it was removed. Choose Download again.")
        with contextlib.suppress(ValueError, OSError, OverflowError):
            # Photo apps sort by this date, so it says when the picture was taken.
            os.utime(target, (time.time(), datetime.fromisoformat(str(item.get("captured_at"))).timestamp()))
        with guard:
            saved[n] = {
                "media_id": str(item.get("media_id") or ""),
                "source": str(item.get("source") or ""),
                "game_name": str(item.get("game_name") or ""),
                "kind": str(item.get("kind") or "screenshot"),
                "captured_at": str(item.get("captured_at") or ""),
                "remote_path": redact_steam_userdata_path(remote),
                "local_path": str(target),
                "folder": target.parent.name,
                "filename": target.name,
                "bytes": actual_size,
                "sha256": actual_sha,
            }
            if hasattr(progress, "update"):
                progress.update(message=f"Saved {len(saved)} of {len(wanted)}")
        report(n, actual_size)

    stopped = False
    with ThreadPoolExecutor(max_workers=max(1, min(DOWNLOADS_AT_ONCE, len(wanted)))) as pool:
        futures = [pool.submit(fetch, n) for n in range(len(wanted))]
        try:
            for future in as_completed(futures):
                future.result()
        except JobCancelledError:
            stopped = True
        finally:
            halt.set()
            for future in futures:
                future.cancel()
    return [saved[n] for n in sorted(saved)], stopped


def _pick_export_target(
    sub_dir: Path,
    filename: str,
    *,
    expected_bytes: int,
    expected_sha: str,
    taken: set[str],
) -> tuple[Path, bool]:
    """Return ``(path, already_there)``: an identical existing copy, or a name no file is using yet."""
    stem, suffix = Path(filename).stem, Path(filename).suffix
    for idx in range(1, 10_000):
        cand = sub_dir / (filename if idx == 1 else f"{stem} ({idx}){suffix}")
        if _name_key(cand) in taken:
            continue
        if cand.is_symlink() or cand.is_dir():
            raise SafetyViolationError(f"{cand} is a folder or a link, so the capture can't be saved there. Rename it, then try again.")
        if not cand.exists():
            return cand, False
        if cand.stat().st_size == expected_bytes and sha256_file(cand).lower() == expected_sha:
            return cand, True
    raise SafetyViolationError(f"Too many different files named {filename} in {sub_dir}.")


def export_media_to_local(
    transport: HandheldTransport,
    *,
    dest_dir: Path,
    remote_paths: list[str] | None = None,
    latest_count: int = 20,
    source: str = "all",
    progress: Any | None = None,
    timeout: int = 120,
    chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
    allowed_roots: Iterable[str | Path] = (),
) -> dict[str, Any]:
    """Export explicit ``remote_paths`` or newest ``latest_count`` media items with SHA-256 verification.

    ``source`` limits ``latest_count`` to one kind of folder, such as ``steam``. When ``progress`` is a
    job that gets cancelled, the captures saved so far are kept and the result has ``stopped`` set.

    Organizes files under ``dest_dir / <Sanitized Game or Source> / <filename>`` and skips files
    already present locally with matching byte size and SHA-256 digest. A different local file with the
    same name is never replaced; the new copy gets a numbered name. ``allowed_roots`` adds folders the
    caller has configured beyond the ones ``validate_media_export_dir`` accepts by default.
    """
    dst_root = validate_media_export_dir(dest_dir, extra_roots=allowed_roots)
    dst_root.mkdir(parents=True, exist_ok=True)
    resolved_dst_root = dst_root.resolve()

    cleaned_requests: list[str] | None = None
    if remote_paths is not None:
        cleaned_requests = []
        for raw_p in remote_paths:
            cand = (raw_p or "").strip()
            if not cand:
                continue
            if not _MEDIA_ID_RE.fullmatch(cand):
                _assert_no_path_traversal(cand, "remote_paths entry")
                ext = PureWindowsPath(cand).suffix.lower() or Path(cand).suffix.lower()
                if ext not in ALL_MEDIA_MIME_TYPES:
                    raise SafetyViolationError(
                        f"Unsupported media file extension in remote_paths: {cand!r}"
                    )
            cleaned_requests.append(cand)
        if not cleaned_requests:
            return {
                "ok": True,
                "dest_dir": str(dst_root),
                "exported_count": 0,
                "skipped_count": 0,
                "total_bytes_transferred": 0,
                "exported": [],
                "skipped": [],
            }
    else:
        if int(latest_count) <= 0:
            return {
                "ok": True,
                "dest_dir": str(dst_root),
                "exported_count": 0,
                "skipped_count": 0,
                "total_bytes_transferred": 0,
                "exported": [],
                "skipped": [],
            }

    eff_latest = max(0, min(EVERY_CAPTURE, int(latest_count)))
    req_py_literal = "None" if cleaned_requests is None else json.dumps(cleaned_requests)
    preflight_py = (
        _MEDIA_DISCOVERY_REMOTE_CORE
        + f"\nreq_list = {req_py_literal}\n"
        + f"latest_n = {eff_latest}\n"
        + f"only_source = {json.dumps(str(source or 'all'))}\n"
        + r"""
def _sha256_ext(p):
    h = hashlib.sha256()
    with open(_ext_path(p), "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()

roots = _discover_canonical_media_roots()
all_items = _scan_all_media_items(roots)

by_med_id = {it["media_id"]: it for it in all_items}
by_real_path = {}
for it in all_items:
    try:
        rk = os.path.normcase(_strip_ext_path(os.path.realpath(_ext_path(it["remote_path"]))))
        by_real_path[rk] = it
    except OSError:
        continue

selected = []
if req_list is not None:
    seen_sel = set()
    for req in req_list:
        if req in by_med_id:
            item = by_med_id[req]
        else:
            clean_req = os.path.normpath(_strip_ext_path(req))
            if _is_reparse_or_link(clean_req):
                print(json.dumps({"ok": False, "error": f"This capture is a link to another place, so it was not copied: {req}"}))
                sys.exit(0)
            matched_roots = [r for r in roots if _is_contained_in_real_root(r["real_path"], clean_req)]
            if not matched_roots or not any(not _has_reparse_between(r["path"], clean_req) for r in matched_roots):
                print(json.dumps({
                    "ok": False,
                    "error": f"Requested path is outside allowlisted handheld media roots: {req}",
                }))
                sys.exit(0)
            try:
                rk_req = os.path.normcase(_strip_ext_path(os.path.realpath(_ext_path(clean_req))))
            except OSError:
                rk_req = ""
            item = by_real_path.get(rk_req)
            if item is None:
                if not os.path.exists(_ext_path(clean_req)):
                    print(json.dumps({"ok": False, "not_found": True, "error": f"Remote media file not found: {req}"}))
                    sys.exit(0)
                print(json.dumps({"ok": False, "error": f"Remote path is not an allowlisted media file: {req}"}))
                sys.exit(0)
        if item["media_id"] not in seen_sel:
            seen_sel.add(item["media_id"])
            selected.append(item)
else:
    selected = [it for it in all_items if only_source in ("all", it["source"])][:latest_n]

def _redact_uid_msg(raw_msg):
    import re as _re
    return _re.sub(r"(?i)(userdata[\\/]+)\d+([\\/]+)", r"\g<1><uid>\g<2>", str(raw_msg or ""))

manifest = []
for it in selected:
    rp = it["remote_path"]
    try:
        ep = _ext_path(rp)
        st = os.lstat(ep)
        if getattr(st, "st_file_attributes", 0) & 0x400 or os.path.islink(ep):
            print(json.dumps({"ok": False, "error": f"This capture is a link to another place, so it was not copied: {_redact_uid_msg(rp)}"}))
            sys.exit(0)
        digest = _sha256_ext(rp)
        exact_sz = int(st.st_size)
    except OSError as exc:
        print(json.dumps({"ok": False, "error": f"Could not hash remote media file {_redact_uid_msg(rp)}: {_redact_uid_msg(exc)}"}))
        sys.exit(0)
    rec = {k: v for k, v in it.items() if k != "_mtime"}
    rec["size_bytes"] = exact_sz
    rec["sha256"] = digest
    manifest.append(rec)

print(json.dumps({"ok": True, "items": manifest}))
"""
    )

    pre_res = transport.run_python(preflight_py, timeout=max(60, int(timeout)))
    if not pre_res.ok or not pre_res.stdout.strip():
        raise SafetyViolationError(
            (pre_res.stderr or "Could not prepare handheld media export manifest.").strip()
        )
    try:
        pre_data = json.loads(pre_res.stdout)
    except json.JSONDecodeError as exc:
        raise SafetyViolationError("The handheld did not send a list of captures this app understands. Choose Refresh.") from exc

    if not isinstance(pre_data, dict) or not pre_data.get("ok"):
        err_str = redact_steam_userdata_path(
            str((pre_data.get("error") if isinstance(pre_data, dict) else "") or "Media export check failed.")
        )
        if isinstance(pre_data, dict) and pre_data.get("not_found"):
            raise FileNotFoundError(err_str)
        raise SafetyViolationError(err_str)

    manifest_items = [it for it in (pre_data.get("items") or []) if isinstance(it, dict)]
    # Check every entry before the first download so a bad one cannot leave a half-finished export.
    for it in manifest_items:
        _validate_media_filename(it.get("filename"))
        json_int(it.get("size_bytes"), "capture size")
        if not re.fullmatch(r"[0-9a-f]{64}", str(it.get("sha256") or "").strip().lower()):
            raise SafetyViolationError("The handheld could not read one of the captures. Choose Refresh, then try again.")

    wanted: list[tuple[dict[str, Any], Path]] = []
    skipped: list[dict[str, Any]] = []
    used_batch_targets: set[str] = set()

    for item in manifest_items:
        folder_label = sanitize_media_folder_name(
            str(item.get("game_name") or item.get("export_folder") or item.get("source_label") or "Handheld Media")
        )
        safe_filename = _validate_media_filename(item.get("filename"))
        expected_bytes = int(item["size_bytes"])
        expected_sha = str(item.get("sha256") or "").strip().lower()
        remote_src = str(item.get("remote_path") or "").strip()

        sub_dir = dst_root / folder_label
        if sub_dir.exists() and (sub_dir.is_symlink() or not sub_dir.is_dir()):
            raise SafetyViolationError(f"{sub_dir} is a file or a link, so captures can't be saved there. Rename it, then try again.")
        sub_dir.mkdir(parents=True, exist_ok=True)

        local_target, already_there = _pick_export_target(
            sub_dir,
            safe_filename,
            expected_bytes=expected_bytes,
            expected_sha=expected_sha,
            taken=used_batch_targets,
        )
        used_batch_targets.add(_name_key(local_target))
        if resolved_dst_root not in local_target.resolve().parents:
            raise SafetyViolationError(f"Export target escaped destination directory: {local_target}")

        if already_there:
            skipped.append({
                "media_id": str(item.get("media_id") or ""),
                "remote_path": redact_steam_userdata_path(remote_src),
                "local_path": str(local_target),
                "folder": folder_label,
                "filename": local_target.name,
                "bytes": expected_bytes,
                "sha256": expected_sha,
                "reason": "already_exists_verified",
            })
            continue
        wanted.append((item, local_target))

    needed = sum(int(item["size_bytes"]) for item, _ in wanted)
    free = int(shutil.disk_usage(dst_root).free)
    if wanted and needed + 256 * 1024**2 > free:
        raise SafetyViolationError(
            f"Not enough free space on this computer. The captures need {needed / 1024**3:.1f} GiB "
            f"and {free / 1024**3:.1f} GiB is free."
        )
    exported, stopped = _download_captures(transport, wanted, progress=progress, chunk_size=chunk_size)

    return {
        "ok": True,
        "dest_dir": str(dst_root),
        "stopped": stopped,
        "exported_count": len(exported),
        "skipped_count": len(skipped),
        "total_bytes_transferred": sum(int(rec["bytes"]) for rec in exported),
        "exported": exported,
        "skipped": skipped,
    }
