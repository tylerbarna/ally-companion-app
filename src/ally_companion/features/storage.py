"""Safe game storage listing, atomic VDF moves, cold archiving, graceful Steam shutdown, and cache cleanup."""

from __future__ import annotations

import json
import re
import secrets
import threading
from pathlib import Path
from typing import Any

from ..device_lock import device_operation
from ..discovery.anti_cheat import ANTI_CHEAT_SCAN_REMOTE_PY
from ..discovery.hardware import HardwareProfile, detect_hardware_profile
from ..discovery.paths import discover_environment
from ..discovery.xbox import XBOX_ADDON_REMOTE_SNIPPET
from ..jobs import JobCancelledError
from ..safety import (
    REMOTE_WIN_LONG_PATH_PREAMBLE,
    SafetyViolationError,
    assert_safe_drive_letter,
    assert_safe_steam_appid,
    assert_safe_windows_target,
    parse_remote_json_result,
    validate_single_folder_name,
    validate_storage_move,
)
from ..transport.base import HandheldTransport, notify_transfer_progress

# What the page and Preview Mode say will happen, in order.
MOVE_STEPS = (
    "Checks that Steam is closed and the drive has enough space",
    "Copies the game, then checks that the number of files and the total size match",
    "Tells Steam where the game is now",
    "Removes the original only after that",
)
ARCHIVE_STEPS = (
    "Checks that Steam is closed and the drive has enough space",
    "Copies the game, then checks that the number of files and the total size match",
    "Hides the game from Steam, so it is no longer updated",
    "Removes the original only after that",
)
RESTORE_ARCHIVE_STEPS = (
    "Checks that Steam is closed and the drive has enough space",
    "Copies the game back, then checks that the number of files and the total size match",
    "Shows the game in Steam again",
    "Removes the archived copy only after that",
)

DEFAULT_ASYNC_MOVE_TIMEOUT_SECONDS = 7200  # 2 hours for large 120+ GiB microSD transfers


def _effective_storage_hardware_model(hw: HardwareProfile) -> str:
    if hw.device_class == "rog_ally_z1" and "rc71l" not in (hw.model or "").lower():
        return f"{hw.model} (RC71L)".strip()
    return hw.model


def parse_appmanifest_acf(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for m in re.finditer(r'"([A-Za-z0-9_]+)"\s+"([^"]*)"', text):
        k, v = m.group(1), m.group(2)
        if k not in fields:
            fields[k] = v
    return fields


def _annotate_volume_metadata(vol: dict[str, Any]) -> dict[str, Any]:
    """Annotate discovered volume metadata, noting secondary NTFS volumes (journaled & symlink-ready)."""
    enriched = dict(vol)
    letter = str(enriched.get("letter") or "").strip().upper()
    fs_raw = str(enriched.get("fs") or "").strip()
    is_ntfs = fs_raw.upper() == "NTFS"
    enriched["is_ntfs"] = is_ntfs
    enriched["journaled"] = is_ntfs
    enriched["symlink_ready"] = is_ntfs
    if is_ntfs and letter and letter != "C":
        enriched["fs_note"] = f"{letter}: is NTFS (journaled & symlink-ready)"
    else:
        enriched.setdefault("fs_note", "")
    return enriched


def _build_dest_volume_metadata(dest_vol: dict[str, Any], dest_letter: str) -> dict[str, Any]:
    """Build destination filesystem capabilities metadata for storage move/archive/restore payloads."""
    fs_raw = str(dest_vol.get("fs") or "").strip()
    is_ntfs = fs_raw.upper() == "NTFS"
    note = (
        f"{dest_letter}: is NTFS (journaled & symlink-ready)"
        if (is_ntfs and dest_letter.upper() != "C")
        else ""
    )
    return {
        "dest_fs": fs_raw,
        "dest_journaled": is_ntfs,
        "dest_symlink_ready": is_ntfs,
        "dest_fs_note": note,
    }


def _validate_target_path_allow_posix(raw_path: str) -> str:
    return assert_safe_windows_target(raw_path)


def _validate_steam_library_root(raw_lib: str) -> str:
    """Validate a Steam library root, permitting non-C: drive roots (e.g. ``D:\\``) via ``<lib>\\steamapps``."""
    cleaned = (raw_lib or "").strip()
    if not cleaned:
        raise SafetyViolationError("Steam library path cannot be empty.")
    if cleaned.startswith("/"):
        base_posix = assert_safe_windows_target(cleaned)
        assert_safe_windows_target(f"{base_posix}/steamapps")
        return base_posix
    trimmed_win = cleaned.replace("/", "\\").rstrip("\\")
    if re.fullmatch(r"[Cc]:", trimmed_win):
        raise SafetyViolationError(f"Protected Windows system drive root cannot be used directly: {raw_lib}")
    concrete_steamapps = assert_safe_windows_target(f"{trimmed_win}\\steamapps")
    if re.fullmatch(r"[A-Za-z]:", trimmed_win):
        return f"{trimmed_win.upper()}\\"
    return concrete_steamapps.rsplit("\\", 1)[0]


def list_installed_games(
    transport: HandheldTransport,
    preferred_data_root: str = "",
    *,
    timeout: int = 25,
) -> dict:
    """List Steam, archived Steam, Xbox, Epic, and GOG games across discovered drives."""
    env = discover_environment(transport, preferred_data_root=preferred_data_root, timeout=timeout)
    annotated_volumes = [_annotate_volume_metadata(v) for v in env.volumes]
    vol_map = {str(v.get("letter") or "").upper(): v for v in annotated_volumes}
    drive_letters = [
        str(v.get("letter") or "").strip().upper()
        for v in annotated_volumes
        if str(v.get("letter") or "").strip()
    ]

    py = (
        "import glob, json, os, re\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + XBOX_ADDON_REMOTE_SNIPPET
        + r"""
try:
    import winreg
except ImportError:
    winreg = None

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

def _safe_glob(pat):
    try:
        return sorted(glob.glob(pat))
    except OSError:
        return []

def parse_acf(txt):
    out = {}
    for m in re.finditer(r'"([A-Za-z0-9_]+)"\s+"([^"]*)"', txt):
        if m.group(1) not in out:
            out[m.group(1)] = m.group(2)
    return out

def safe_install_name(raw):
    s = (raw or "").strip()
    if not s or s in (".", "..") or any(c in s for c in ("/", "\\", ":", "\x00")):
        return ""
    return s

def dir_size_safe(root_dir):
    total = 0
    stack = [root_dir]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            total += int(entry.stat(follow_symlinks=False).st_size)
                    except OSError:
                        continue
        except OSError:
            continue
    return total

steam_libs = %s
xbox_roots = %s
drive_letters = %s
games = []
active_libs_norm = set()

for lib in steam_libs:
    lib_norm = os.path.normcase(os.path.normpath(lib))
    if lib_norm in active_libs_norm:
        continue
    active_libs_norm.add(lib_norm)
    sa = os.path.join(lib, "steamapps")
    if not _safe_isdir(sa):
        continue
    drive = lib[0].upper() if len(lib) >= 2 and lib[1] == ":" else ""
    for acf in _safe_glob(os.path.join(sa, "appmanifest_*.acf")):
        try:
            with open(acf, "r", encoding="utf-8", errors="replace") as afh:
                txt = afh.read()
        except OSError:
            continue
        meta = parse_acf(txt)
        appid = meta.get("appid", "").strip()
        name = meta.get("name", "").strip()
        inst = safe_install_name(meta.get("installdir", ""))
        try:
            size_b = int(meta.get("SizeOnDisk") or 0)
        except (TypeError, ValueError):
            size_b = 0
        if not appid or not name or not inst:
            continue
        if "steamworks" in name.lower() or "proton" in name.lower():
            continue
        games.append({
            "store": "steam",
            "id": appid,
            "name": name,
            "drive": drive,
            "library": lib,
            "installdir": inst,
            "install_dir": os.path.join(sa, "common", inst),
            "size_bytes": size_b,
            "acf_path": acf,
        })

extra_archives = [
    p.strip()
    for p in os.environ.get("ALLY_COMPANION_STEAM_ARCHIVES", "").split(os.pathsep)
    if p.strip()
]
archive_candidates = [f"{dl}:\\SteamArchive" for dl in drive_letters if len(dl) == 1] + extra_archives
seen_arch_roots = set()
for arch_root in archive_candidates:
    norm_arch = os.path.normcase(os.path.normpath(arch_root))
    if norm_arch in active_libs_norm or norm_arch in seen_arch_roots:
        continue
    seen_arch_roots.add(norm_arch)
    arch_sa = os.path.join(arch_root, "steamapps")
    if not _safe_isdir(arch_sa):
        continue
    adrive = arch_root[0].upper() if len(arch_root) >= 2 and arch_root[1] == ":" else ""
    for acf in _safe_glob(os.path.join(arch_sa, "appmanifest_*.acf")):
        try:
            with open(acf, "r", encoding="utf-8", errors="replace") as afh:
                txt = afh.read()
        except OSError:
            continue
        meta = parse_acf(txt)
        appid = meta.get("appid", "").strip()
        name = meta.get("name", "").strip()
        inst = safe_install_name(meta.get("installdir", ""))
        if not appid or not name or not inst:
            continue
        inst_full = os.path.join(arch_sa, "common", inst)
        try:
            size_b = int(meta.get("SizeOnDisk") or 0)
        except (TypeError, ValueError):
            size_b = 0
        if size_b <= 0 and _safe_isdir(inst_full):
            size_b = dir_size_safe(inst_full)
        games.append({
            "store": "steam_archived",
            "id": appid,
            "name": name,
            "drive": adrive,
            "library": arch_root,
            "installdir": inst,
            "install_dir": inst_full,
            "size_bytes": size_b,
            "acf_path": acf,
        })

for xr in xbox_roots:
    if not _safe_isdir(xr):
        continue
    drive = xr[0].upper() if len(xr) >= 2 and xr[1] == ":" else ""
    try:
        entries = sorted(os.listdir(xr))
    except OSError:
        continue
    for entry in entries:
        full = os.path.join(xr, entry)
        try:
            is_d = os.path.isdir(full) and not os.path.islink(full)
        except OSError:
            continue
        if is_d and not ally_xbox_is_addon(full):
            games.append({
                "store": "xbox",
                "id": entry,
                "name": entry,
                "drive": drive,
                "library": xr,
                "install_dir": full,
                "size_bytes": dir_size_safe(full),
            })

epic_dir = os.environ.get("ALLY_COMPANION_EPIC_MANIFESTS") or os.path.join(
    os.environ.get("ProgramData", r"C:\ProgramData"),
    r"Epic\EpicGamesLauncher\Data\Manifests",
)
if _safe_isdir(epic_dir):
    try:
        epic_files = sorted(os.listdir(epic_dir))
    except OSError:
        epic_files = []
    seen_epic = set()
    for fn in epic_files:
        if not fn.lower().endswith(".item"):
            continue
        try:
            with open(os.path.join(epic_dir, fn), "r", encoding="utf-8", errors="replace") as efh:
                edata = json.loads(efh.read())
        except (OSError, ValueError):
            continue
        if not isinstance(edata, dict):
            continue
        app_name = str(edata.get("AppName") or "").strip()
        disp_name = str(edata.get("DisplayName") or "").strip()
        iloc_raw = str(edata.get("InstallLocation") or "").strip()
        if not app_name or not disp_name or not iloc_raw or app_name in seen_epic:
            continue
        iloc = os.path.normpath(iloc_raw)
        if not _safe_isdir(iloc):
            continue
        seen_epic.add(app_name)
        try:
            esize = int(edata.get("InstallSize") or 0)
        except (TypeError, ValueError):
            esize = 0
        if esize <= 0:
            esize = dir_size_safe(iloc)
        edrive = iloc[0].upper() if len(iloc) >= 2 and iloc[1] == ":" else ""
        games.append({
            "store": "epic",
            "id": app_name,
            "name": disp_name,
            "drive": edrive,
            "library": os.path.dirname(iloc),
            "install_dir": iloc,
            "size_bytes": esize,
        })

if winreg:
    seen_gog = set()
    for gog_sub in (r"SOFTWARE\WOW6432Node\GOG.com\Games", r"SOFTWARE\GOG.com\Games"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, gog_sub) as gk:
                gidx = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(gk, gidx)
                        gidx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(gk, sub_name) as gsub:
                            def _qv(vname, _k=gsub):
                                try:
                                    v, _ = winreg.QueryValueEx(_k, vname)
                                    return str(v or "").strip()
                                except OSError:
                                    return ""
                            gpath_raw = _qv("path") or _qv("PATH")
                            gname = _qv("gameName") or _qv("GAMENAME") or sub_name
                            gid = _qv("gameID") or _qv("GAMEID") or sub_name
                    except OSError:
                        continue
                    if not gpath_raw or gid in seen_gog:
                        continue
                    gpath = os.path.normpath(gpath_raw)
                    if not _safe_isdir(gpath):
                        continue
                    seen_gog.add(gid)
                    gdrive = gpath[0].upper() if len(gpath) >= 2 and gpath[1] == ":" else ""
                    games.append({
                        "store": "gog",
                        "id": gid,
                        "name": gname,
                        "drive": gdrive,
                        "library": os.path.dirname(gpath),
                        "install_dir": gpath,
                        "size_bytes": dir_size_safe(gpath),
                    })
        except OSError:
            continue

%s
for _g in games:
    _g["has_anticheat_binaries"] = anti_cheat_in(_g.get("install_dir", ""))

print(json.dumps(games))
""" % (  # noqa: UP031
        json.dumps(env.steam_libraries),
        json.dumps(env.xbox_roots),
        json.dumps(drive_letters),
        ANTI_CHEAT_SCAN_REMOTE_PY,
    )
    )

    res = transport.run_python(py, timeout=timeout)
    try:
        games = json.loads(res.stdout) if (res.ok and res.stdout.strip()) else []
    except json.JSONDecodeError:
        games = []
    for g in games:
        vol = vol_map.get(str(g.get("drive") or "").upper(), {})
        g["filesystem"] = vol.get("fs", "")
        g["can_move_to_sd"] = g.get("store") == "steam"
    return {
        "volumes": annotated_volumes,
        "steam_path": env.steam_path,
        "steam_libraries": env.steam_libraries,
        "games": games,
    }


def _query_running_process_exes(transport: HandheldTransport, *, timeout: int = 10) -> list[str]:
    ps_procs = "(Get-Process -ErrorAction SilentlyContinue | Select-Object -ExpandProperty ProcessName) -join ','"
    proc_res = transport.run_powershell(ps_procs, timeout=timeout)
    if not proc_res.ok:
        raise SafetyViolationError(
            f"Could not check which programs are running, so nothing was moved. Try again. ({(proc_res.stderr or 'no answer').strip()})"
        )
    if not proc_res.stdout.strip():
        # Windows always has processes, so an empty list means the query failed rather than "Steam is closed".
        raise SafetyViolationError("Could not list running programs on the handheld, so the transfer was not started.")
    return [f"{p.strip()}.exe" for p in proc_res.stdout.split(",") if p.strip()]


def _probe_remote_steam_source(
    transport: HandheldTransport,
    *,
    install_dir: str,
    acf_path: str,
    game_name: str,
    fallback_bytes: int,
    timeout: int = 45,
) -> int:
    size_py = (
        "import json, os, sys\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + r"""
src_dir = %s
acf_path = %s
try:
    ok_paths = os.path.isdir(src_dir) and os.path.isfile(acf_path)
except OSError:
    ok_paths = False
if not ok_paths:
    print(json.dumps({"ok": False, "error": "This game is no longer in Steam's folder on the handheld. Choose Refresh, then try again."}))
    sys.exit(0)
def _is_reparse(p):
    try:
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return True

files = 0; total = 0
for r, dnames, fs in os.walk(src_dir, onerror=lambda _e: None):
    dnames[:] = [d for d in dnames if not _is_reparse(os.path.join(r, d))]
    for f in fs:
        p = os.path.join(r, f)
        try:
            if not _is_reparse(p):
                total += int(os.stat(p).st_size)
                files += 1
        except OSError:
            continue
print(json.dumps({"ok": True, "files": files, "bytes": total}))
""" % (json.dumps(install_dir), json.dumps(acf_path))  # noqa: UP031
    )
    sres = transport.run_python(size_py, timeout=timeout)
    actual_bytes = max(0, int(fallback_bytes))
    if sres.ok and sres.stdout.strip():
        try:
            sdata = json.loads(sres.stdout)
            if isinstance(sdata, dict):
                if not sdata.get("ok"):
                    raise SafetyViolationError(sdata.get("error") or "Source game directory is missing.")
                if int(sdata.get("files") or 0) == 0:
                    raise SafetyViolationError(f"The folder of {game_name} is empty, so there is nothing to move.")
                actual_bytes = max(actual_bytes, int(sdata.get("bytes") or 0))
        except json.JSONDecodeError:
            pass
    return actual_bytes


def _steam_vdf_path_from_inventory(inv: dict) -> str:
    sp = str(inv.get("steam_path") or "").strip()
    if not sp:
        return ""
    if sp.startswith("/") and not sp.startswith("//"):
        return f"{sp.rstrip('/')}/steamapps/libraryfolders.vdf"
    trimmed_sp = sp.rstrip("\\/")
    return f"{trimmed_sp}\\steamapps\\libraryfolders.vdf"


def _require_steam_vdf_path_from_inventory(inv: dict) -> str:
    vdf_path = _steam_vdf_path_from_inventory(inv)
    if not vdf_path:
        raise SafetyViolationError("Steam's list of game folders was not found on the handheld. Open Steam there once, then try again.")
    return vdf_path


_STEAM_REMOTE_TRANSFER_PREAMBLE = (
    "import ctypes, json, os, re, shutil, stat, subprocess, sys, time\n"
    + REMOTE_WIN_LONG_PATH_PREAMBLE
    + "\nenable_remote_win_long_paths()\n"
    + r"""
def _clear_ro(func, path, _exc_info):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass

def _cleanup_dest(d_dir, d_acf, c_flag=""):
    if os.path.isdir(d_dir):
        shutil.rmtree(d_dir, onerror=_clear_ro)
    for fp in (d_acf, c_flag):
        if fp and os.path.isfile(fp):
            try:
                os.chmod(fp, stat.S_IWRITE)
            except OSError:
                pass
            try:
                os.remove(fp)
            except OSError:
                pass

if hasattr(ctypes, "windll"):
    ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)  # Stay awake until this script exits.

def _remove_moved_source(src_dir, acf_path, dest_dir, dest_acf, vdf_path, vdf_before):
    # Deletes the original after a verified copy; returns "" or the reason nothing was deleted.
    # Renaming the source manifest is atomic, so this and a cancel cleanup can never both act on the same game.
    claimed = acf_path + ".ally_moved"
    try:
        os.replace(acf_path, claimed)
    except OSError as exc:
        reason = f"the source manifest could not be claimed ({exc})"
    else:
        if os.path.isdir(dest_dir) and os.path.isfile(dest_acf):
            shutil.rmtree(src_dir, onerror=_clear_ro)
            try:
                os.chmod(claimed, stat.S_IWRITE)
                os.remove(claimed)
            except OSError:
                pass
            return ""
        os.replace(claimed, acf_path)
        reason = "the new copy was removed by a cancel request"
    tmp = vdf_path + f".undo.{os.getpid()}"
    with open(tmp, "wb") as wf:
        wf.write(vdf_before)
        wf.flush()
        os.fsync(wf.fileno())
    os.replace(tmp, vdf_path)
    return reason

def _is_reparse(p):
    if os.path.islink(p):
        return True
    try:
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _scan(root):
    files = 0
    total = 0
    walk_errors = []
    for r, dnames, fs in os.walk(root, onerror=walk_errors.append):
        dnames[:] = [d for d in dnames if not _is_reparse(os.path.join(r, d))]
        for f in fs:
            p = os.path.join(r, f)
            if not _is_reparse(p):
                files += 1
                total += int(os.stat(p).st_size)
    if walk_errors:
        raise walk_errors[0]
    return files, total

def _probe_vol(target_path):
    if os.name != "nt" or not hasattr(ctypes, "windll"):
        return "", 0, ""
    try:
        from ctypes import wintypes
        drv, _ = os.path.splitdrive(os.path.abspath(target_path))
        if not drv:
            return "", 0, ""
        root = drv + "\\"
        k32 = ctypes.windll.kernel32
        dtype = int(k32.GetDriveTypeW(wintypes.LPCWSTR(root)))
        vol_buf = ctypes.create_unicode_buffer(261)
        fs_buf = ctypes.create_unicode_buffer(261)
        serial = wintypes.DWORD(0)
        max_comp = wintypes.DWORD(0)
        flags = wintypes.DWORD(0)
        ok_info = k32.GetVolumeInformationW(
            wintypes.LPCWSTR(root), vol_buf, 260, ctypes.byref(serial),
            ctypes.byref(max_comp), ctypes.byref(flags), fs_buf, 260,
        )
        return (fs_buf.value if ok_info else "").strip(), dtype, (vol_buf.value if ok_info else "").strip()
    except Exception:
        return "", 0, ""

def _copy_game(src_dir, dest_dir, dest_fs, dest_dtype, cancel_flag):
    # Raises RuntimeError("CANCELLED") soon after cancel_flag appears.
    if os.path.exists(cancel_flag):
        raise RuntimeError("CANCELLED")
    if os.name == "nt" and shutil.which("robocopy"):
        mt_flag = "/MT:1" if ((dest_fs.upper() == "EXFAT") or (dest_dtype == 2) or (dest_fs.upper() != "NTFS")) else "/MT:4"
        rc = subprocess.Popen(
            ["robocopy", src_dir, dest_dir, "/E", "/XJ", "/XJF", "/COPY:DAT", "/DCOPY:DAT", "/R:2", "/W:2", "/NP", "/NFL", "/NDL", "/NJH", "/NJS", mt_flag],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        while rc.poll() is None:
            if os.path.exists(cancel_flag):
                rc.terminate()
                rc.wait(timeout=10)
                raise RuntimeError("CANCELLED")
            time.sleep(0.3)
        if rc.returncode >= 8:
            raise RuntimeError(f"Windows could not copy all files (Robocopy code {rc.returncode}). The original was kept.")
    else:
        walk_errs = []
        for r, dirs, files in os.walk(src_dir, onerror=walk_errs.append):
            if os.path.exists(cancel_flag):
                raise RuntimeError("CANCELLED")
            dirs[:] = [d for d in dirs if not _is_reparse(os.path.join(r, d))]
            rel = os.path.relpath(r, src_dir)
            target_sub = dest_dir if rel == "." else os.path.join(dest_dir, rel)
            os.makedirs(target_sub, exist_ok=True)
            for d in dirs:
                os.makedirs(os.path.join(target_sub, d), exist_ok=True)
            for f in files:
                if os.path.exists(cancel_flag):
                    raise RuntimeError("CANCELLED")
                sp = os.path.join(r, f)
                if not _is_reparse(sp):
                    shutil.copy2(sp, os.path.join(target_sub, f))
        if walk_errs:
            raise walk_errs[0]
    if os.path.exists(cancel_flag):
        raise RuntimeError("CANCELLED")

def _sanitize_library_label(raw_label):
    cleaned = re.sub(r'[\x00-\x1f"\\]+', "", (raw_label or "").strip())
    return cleaned[:48] if cleaned else "AllyCompanionLibrary"

def _parse_vdf(raw_text):
    cleaned = (raw_text or "").lstrip("\ufeff")
    token_re = re.compile(r'\s+|//[^\r\n]*|"((?:\\.|[^"\\\r\n])*)"|(\{)|(\})|(\S+)')
    tokens = []
    for match in token_re.finditer(cleaned):
        s_val, ob_val, cb_val, bad_val = match.groups()
        if bad_val is not None:
            raise ValueError(f"Malformed VDF syntax near {bad_val[:24]!r}")
        if s_val is not None or ob_val is not None or cb_val is not None:
            tokens.append((s_val or "", ob_val or "", cb_val or ""))
    if not tokens:
        raise ValueError("it is empty or damaged")
    pos = [0]
    def _blk(expect_close=False):
        obj = {}
        while pos[0] < len(tokens):
            s, ob, cb = tokens[pos[0]]
            if cb:
                if not expect_close:
                    raise ValueError("Unexpected '}' at root of VDF")
                pos[0] += 1
                return obj
            if ob:
                raise ValueError("Unexpected '{' in VDF")
            k = s.replace('\\\\', '\\').replace('\\"', '"')
            pos[0] += 1
            if pos[0] >= len(tokens):
                raise ValueError("Truncated key without value in VDF")
            ns, nob, ncb = tokens[pos[0]]
            if nob:
                pos[0] += 1
                obj[k] = _blk(expect_close=True)
            elif ncb:
                raise ValueError("Unexpected '}' after key in VDF")
            else:
                obj[k] = ns.replace('\\\\', '\\').replace('\\"', '"')
                pos[0] += 1
        if expect_close:
            raise ValueError("Unclosed '{' block in VDF")
        return obj
    return _blk(expect_close=False)

def _dump_vdf(obj, indent=0):
    lines = []
    pad = "\t" * indent
    for k, v in obj.items():
        ek = str(k).replace("\\", "\\\\").replace('"', '\\"')
        if isinstance(v, dict):
            lines.append(f'{pad}"{ek}"')
            lines.append(f'{pad}{{')
            lines.append(_dump_vdf(v, indent + 1))
            lines.append(f'{pad}}}')
        else:
            ev = str(v).replace("\\", "\\\\").replace('"', '\\"')
            lines.append(f'{pad}"{ek}"\t\t"{ev}"')
    return "\n".join(lines)

def _read_existing_lf_meta(lf_file):
    if not os.path.isfile(lf_file):
        return "", ""
    try:
        with open(lf_file, "r", encoding="utf-8", errors="replace") as lfh:
            parsed = _parse_vdf(lfh.read())
        blk = parsed.get("libraryfolder")
        if isinstance(blk, dict):
            lbl = re.sub(r'[\x00-\x1f"\\]+', "", str(blk.get("label") or "").strip())[:48]
            cid = re.sub(r'[\x00-\x1f"\\]+', "", str(blk.get("contentid") or "").strip())
            return lbl, cid
    except Exception:
        pass
    return "", ""
"""
)


def _parse_move_command_result(res: Any, default_error: str = "Transfer failed") -> dict:
    out = parse_remote_json_result(
        res, default_error,
        if_lost="It may still be copying, and the original stays until the copy is complete. Look at the list of games in a few minutes.",
    )
    if out.get("ok") is False:
        raise SafetyViolationError(str(out.get("error") or default_error))
    return out


def preview_or_move_steam_game(
    transport: HandheldTransport,
    *,
    appid: str,
    dest_drive_letter: str,
    dry_run: bool = True,
    preferred_data_root: str = "",
    move_timeout: int = DEFAULT_ASYNC_MOVE_TIMEOUT_SECONDS,
    probe_timeout: int = 45,
    proc_timeout: int = 10,
) -> dict:
    """Preview or safely move a Steam game between NTFS/exFAT libraries with full parity checks."""
    dest_letter = assert_safe_drive_letter(dest_drive_letter)
    hw = detect_hardware_profile(transport)
    inv = list_installed_games(transport, preferred_data_root=preferred_data_root)
    target = next(
        (g for g in inv["games"] if g["id"] == str(appid) and g.get("store") != "steam_archived"),
        None,
    )
    if not target:
        raise SafetyViolationError(f"Game '{appid}' was not found in any active Steam or Xbox library.")

    dest_vol = next((v for v in inv["volumes"] if v["letter"].upper() == dest_letter), None)
    if not dest_vol:
        raise SafetyViolationError(f"Drive {dest_letter}: was not found. If it is a memory card, check that it is in the handheld.")

    if target["drive"].upper() == dest_vol["letter"].upper():
        raise SafetyViolationError(f"{target['name']} is already on drive {dest_vol['letter']}:.")

    if target.get("store") == "steam":
        assert_safe_steam_appid(appid)
        validate_single_folder_name(target.get("installdir") or Path(target["install_dir"]).name, "game folder")
        _validate_target_path_allow_posix(target["install_dir"])

    procs = _query_running_process_exes(transport, timeout=proc_timeout)

    actual_bytes = int(target.get("size_bytes") or 0)
    if target.get("store") == "steam":
        actual_bytes = _probe_remote_steam_source(
            transport,
            install_dir=target["install_dir"],
            acf_path=target.get("acf_path", ""),
            game_name=target["name"],
            fallback_bytes=actual_bytes,
            timeout=probe_timeout,
        )

    check = validate_storage_move(
        store_type=target["store"],
        dest_fs=dest_vol.get("fs", ""),
        running_processes=procs,
        transfer_bytes=actual_bytes,
        dest_free_bytes=int(dest_vol.get("free_bytes") or 0),
        hardware_model=_effective_storage_hardware_model(hw),
    )
    if target.get("store") != "steam":
        raise SafetyViolationError(
            "Only Steam games can be moved here. Keep Xbox, Epic, and GOG games in their store folders."
        )

    existing_dest_lib = next(
        (lib for lib in inv.get("steam_libraries", []) if lib.upper().startswith(f"{dest_letter}:\\")),
        "",
    )
    dest_lib = existing_dest_lib or f"{dest_letter}:\\SteamLibrary"
    dest_lib = _validate_steam_library_root(dest_lib)
    dest_meta = _build_dest_volume_metadata(dest_vol, dest_letter)

    if dry_run:
        return {
            "dry_run": True,
            "game": target["name"],
            "from": target["library"],
            "to": dest_lib,
            "dest_drive": dest_letter,
            **dest_meta,
            "size_gb": round(actual_bytes / (1024**3), 2),
            "size_bytes": actual_bytes,
            "advisories": check["advisories"],
            "safety_steps": list(MOVE_STEPS),
        }

    steam_vdf_path = _require_steam_vdf_path_from_inventory(inv)
    py_move = _build_cold_archive_transfer_script(
        src_dir=target["install_dir"],
        acf_path=target["acf_path"],
        src_lib=target["library"],
        dest_lib=dest_lib,
        appid=str(appid),
        vdf_path=steam_vdf_path,
        mode="move",
    )

    with device_operation(transport, "storage.move"):
        move_res = transport.run_python(py_move, timeout=move_timeout)
    out = _parse_move_command_result(move_res, default_error="Move failed")
    out.update(dest_meta)
    return out


def _transfer_paths(dest_lib: str, installdir: str, appid: str) -> dict[str, str]:
    """Where a game's folder, manifest and stop signal go in a Steam library or archive."""
    folder = validate_single_folder_name(installdir, "game folder")
    sep = "/" if dest_lib.startswith("/") and not dest_lib.startswith("//") else "\\"
    steamapps = dest_lib.rstrip("/" if sep == "/" else "\\/") + sep + "steamapps" + sep
    return {
        "dest_dir": f"{steamapps}common{sep}{folder}",
        "dest_acf": f"{steamapps}appmanifest_{appid}.acf",
        "cancel_flag": f"{steamapps}.ally_cancel_{appid}_{secrets.token_hex(4)}",
    }


def _run_transfer_with_progress(
    transport: HandheldTransport,
    script: str,
    *,
    operation: str,
    game: str,
    src_dir: str,
    acf_path: str,
    paths: dict[str, str],
    total_bytes: int,
    progress: Any,
    timeout: int,
    poll_interval_seconds: float = 1.0,
    poll_timeout: int = 10,
) -> Any:
    """Run a transfer script while reporting copied bytes. A stop request removes only a copy known to be partial."""
    dest_dir, dest_acf, cancel_flag = paths["dest_dir"], paths["dest_acf"], paths["cancel_flag"]
    worker_box: dict[str, Any] = {}

    def _exec() -> None:
        try:
            worker_box["result"] = transport.run_python(script, timeout=max(60, int(timeout)))
        except BaseException as exc:  # noqa: BLE001
            worker_box["exc"] = exc

    if progress is not None and hasattr(progress, "is_cancelled") and progress.is_cancelled():
        raise JobCancelledError(f"Stopped. {game} was not touched.")

    # Only a folder that was not there before may be cleaned up later. An older copy must never be mistaken for ours.
    looked = transport.run_python(
        f"import json, os\nprint(json.dumps({{'exists': os.path.lexists({json.dumps(dest_dir)})}}))\n", timeout=30
    )
    if '"exists": true' in (looked.stdout or ""):
        raise SafetyViolationError(f"There is already a copy of {game} in {dest_dir}. Check it and remove it first.")
    dest_was_free = bool(looked.ok and '"exists": false' in (looked.stdout or ""))

    with device_operation(transport, operation):
        worker = threading.Thread(target=_exec, name="steam-transfer", daemon=True)
        worker.start()

        wait_step = max(0.05, float(poll_interval_seconds))
        cancel_sent = False
        while worker.is_alive():
            worker.join(timeout=wait_step)
            if not worker.is_alive():
                break
            if progress is not None and hasattr(progress, "is_cancelled") and progress.is_cancelled():
                if not cancel_sent:
                    cancel_sent = True
                    signal_py = (
                        "import os\n"
                        f"p = {json.dumps(cancel_flag)}\n"
                        "os.makedirs(os.path.dirname(p), exist_ok=True)\n"
                        "open(p, 'w', encoding='utf-8').write('1')\n"
                    )
                    transport.run_python(signal_py, timeout=poll_timeout)
                continue

            poll_py = (
                "import json, os\n"
                + REMOTE_WIN_LONG_PATH_PREAMBLE
                + "\nenable_remote_win_long_paths()\n"
                + f"d = {json.dumps(dest_dir)}\n"
                "tot = 0\n"
                "try:\n"
                "    if os.path.isdir(d):\n"
                "        for r, _, fs in os.walk(d, onerror=lambda _e: None):\n"
                "            for f in fs:\n"
                "                p = os.path.join(r, f)\n"
                "                try:\n"
                "                    if not os.path.islink(p):\n"
                "                        tot += int(os.stat(p).st_size)\n"
                "                except OSError:\n"
                "                    pass\n"
                "except OSError:\n"
                "    pass\n"
                "print(json.dumps({'bytes': tot}))\n"
            )
            pres = transport.run_python(poll_py, timeout=poll_timeout)
            if pres.ok and pres.stdout.strip():
                try:
                    pbytes = min(total_bytes, max(0, int(json.loads(pres.stdout).get("bytes") or 0)))
                    if progress is not None and hasattr(progress, "update"):
                        done = {"stage": "checking", "message": f"Checking the copy of {game}"} if pbytes >= total_bytes else {"stage": "copying"}
                        progress.update(bytes_done=pbytes, bytes_total=total_bytes, **done)
                    elif callable(progress):
                        progress(pbytes, total_bytes)
                except (ValueError, TypeError, json.JSONDecodeError):
                    pass

        if "exc" in worker_box:
            raise worker_box["exc"]

        move_res = worker_box.get("result")
        if move_res is None:
            raise SafetyViolationError("The copy ended without a result.")

        parsed_stdout: dict[str, Any] = {}
        if move_res.stdout and move_res.stdout.strip():
            try:
                cand = json.loads(move_res.stdout)
                if isinstance(cand, dict):
                    parsed_stdout = cand
            except json.JSONDecodeError:
                parsed_stdout = {}

        committed_ok = bool(move_res.ok and parsed_stdout.get("ok") is True)
        preflight_refused = bool(parsed_stdout.get("preflight_refused"))
        was_cancelled = (not committed_ok) and (
            bool(parsed_stdout.get("cancelled"))
            or move_res.returncode == 2
            or (cancel_sent and not move_res.ok)
            or (progress is not None and hasattr(progress, "is_cancelled") and progress.is_cancelled() and not move_res.ok)
        )
        if (committed_ok and cancel_sent) or (was_cancelled and preflight_refused):
            unlink_flag_py = (
                "import os\n"
                f"p = {json.dumps(cancel_flag)}\n"
                "if os.path.isfile(p):\n"
                "    try: os.remove(p)\n"
                "    except OSError: pass\n"
            )
            transport.run_python(unlink_flag_py, timeout=max(10, int(poll_timeout)))
        if was_cancelled and preflight_refused:
            raise JobCancelledError(f"Stopped. {game} was not touched.")
        if was_cancelled and parsed_stdout.get("cancelled"):
            raise JobCancelledError(f"Stopped. {game} is still where it was, and the partial copy was removed.")
        if was_cancelled:
            # The handheld never confirmed the cancel, so its copy may still be running. Leave the cancel flag for it,
            # and only discard the new copy after claiming the original's manifest (see _remove_moved_source).
            cleanup_py = (
                _STEAM_REMOTE_TRANSFER_PREAMBLE
                + r"""
src_dir = %s
acf_path = %s
dest_dir = %s
dest_acf = %s
held = acf_path + ".ally_cancel"
trash = dest_dir + ".ally_cancelled_" + str(os.getpid())
cleaned = False
try:
    os.replace(acf_path, held)
except OSError:
    held = ""
if held:
    try:
        src_total = _scan(src_dir)
        dst_total = _scan(dest_dir) if os.path.isdir(dest_dir) else (0, 0)
        if src_total[0] >= dst_total[0] and src_total[1] >= dst_total[1]:
            if os.path.isdir(dest_dir):
                os.replace(dest_dir, trash)
            _cleanup_dest(trash, dest_acf)
            cleaned = True
    except OSError:
        pass
    finally:
        os.replace(held, acf_path)
print(json.dumps({"ok": True, "cleaned": cleaned}))
""" % (  # noqa: UP031
                    json.dumps(src_dir),
                    json.dumps(acf_path),
                    json.dumps(dest_dir),
                    json.dumps(dest_acf),
                )
            )
            cleaned_res = transport.run_python(cleanup_py, timeout=max(300, int(poll_timeout))) if dest_was_free else None
            if cleaned_res is not None and cleaned_res.ok and '"cleaned": true' in (cleaned_res.stdout or ""):
                raise JobCancelledError(f"Stopped. {game} is still where it was, and the partial copy was removed.")
            raise JobCancelledError(
                f"Stopped, but the handheld did not confirm where, so nothing was deleted. "
                f"Check {src_dir} and {dest_dir} before removing either copy of {game}."
            )
    return move_res


def run_steam_move_with_progress(
    transport: HandheldTransport,
    *,
    appid: str,
    dest_drive_letter: str,
    preferred_data_root: str = "",
    progress: Any | None = None,
    move_timeout: int = DEFAULT_ASYNC_MOVE_TIMEOUT_SECONDS,
    poll_interval_seconds: float = 1.0,
    poll_timeout: int = 10,
) -> dict:
    """Execute a long-running Steam game move with live byte progress polling and cooperative cancel cleanup.

    Args:
        transport: Active handheld transport.
        appid: Numeric Steam AppID to move.
        dest_drive_letter: Target drive letter (A-Z).
        preferred_data_root: Optional companion backup root override.
        progress: Optional ``ProgressReporter`` or ``(done, total)`` callback.
        move_timeout: Subprocess timeout in seconds (defaults to 7200s / 2 hours for microSD transfers).
        poll_interval_seconds: Seconds between destination size polls and cancellation checks.
        poll_timeout: Timeout in seconds for each lightweight destination byte-count poll.
    """
    if progress is not None and hasattr(progress, "is_cancelled") and progress.is_cancelled():
        raise JobCancelledError("Stopped. The game was not touched.")

    if progress is not None and hasattr(progress, "update"):
        progress.update(pct=2.0, stage="validating", message="Checking Steam and free space")

    clean_dest_letter = assert_safe_drive_letter(dest_drive_letter)
    preview = preview_or_move_steam_game(
        transport,
        appid=appid,
        dest_drive_letter=clean_dest_letter,
        dry_run=True,
        preferred_data_root=preferred_data_root,
    )
    inv = list_installed_games(transport, preferred_data_root=preferred_data_root)
    target = next(
        (g for g in inv["games"] if g["id"] == str(appid) and g.get("store") == "steam"),
        None,
    )
    if not target:
        raise SafetyViolationError(f"Steam game '{appid}' is no longer available to move.")
    dest_vol = next((v for v in inv["volumes"] if v["letter"].upper() == clean_dest_letter), {})
    dest_meta = _build_dest_volume_metadata(dest_vol, clean_dest_letter)

    total_bytes = max(1, int(preview.get("size_bytes") or target.get("size_bytes") or 1))
    dest_lib = str(preview["to"])
    paths = _transfer_paths(dest_lib, target.get("installdir") or Path(target["install_dir"]).name, str(appid))

    notify_transfer_progress(progress, 0, total_bytes)
    if progress is not None and hasattr(progress, "update"):
        progress.update(
            stage="copying",
            message=f"Copying {target['name']} to {dest_lib}",
            bytes_done=0,
            bytes_total=total_bytes,
        )

    steam_vdf_path = _require_steam_vdf_path_from_inventory(inv)
    async_move_py = (
        _STEAM_REMOTE_TRANSFER_PREAMBLE
        + r"""
src_dir = %s
acf_path = %s
src_lib = %s
dest_lib = %s
appid = %s
vdf_path = %s
cancel_flag = %s

folder_name = os.path.basename(os.path.normpath(src_dir))
dest_sa = os.path.join(dest_lib, "steamapps")
dest_common = os.path.join(dest_sa, "common")
os.makedirs(dest_common, exist_ok=True)
dest_dir = os.path.join(dest_common, folder_name)
dest_acf = os.path.join(dest_sa, os.path.basename(acf_path))

if sys.platform == "win32" and any(str(p).strip().startswith("/") for p in (src_dir, dest_lib, acf_path, vdf_path)):
    print(json.dumps({"ok": False, "preflight_refused": True, "error": "Drive-less forward-slash paths are blocked on Windows."}))
    sys.exit(1)
if os.path.exists(dest_dir):
    print(json.dumps({"ok": False, "preflight_refused": True, "error": f"Destination folder already exists: {dest_dir}"}))
    sys.exit(1)
if not os.path.isdir(src_dir) or not os.path.isfile(acf_path):
    print(json.dumps({"ok": False, "preflight_refused": True, "error": "This game is no longer in Steam's folder on the handheld. Choose Refresh, then try again."}))
    sys.exit(1)

sf, sb = _scan(src_dir)
if sf == 0:
    print(json.dumps({"ok": False, "preflight_refused": True, "error": "Source game directory contains zero files."}))
    sys.exit(1)

dest_fs, dest_dtype, vol_lbl = _probe_vol(dest_lib)
lib_label = re.sub(r'[\x00-\x1f"\\]+', "", (vol_lbl or "").strip())[:48] or "AllyCompanionLibrary"

try:
    _copy_game(src_dir, dest_dir, dest_fs, dest_dtype, cancel_flag)
    shutil.copy2(acf_path, dest_acf)
    df, db = _scan(dest_dir)
    if sf != df or sb != db or df == 0:
        raise RuntimeError(f"The copy does not match the original, so the original was kept. (Original: {sf} files, {sb} bytes. Copy: {df} files, {db} bytes.)")
except Exception as exc:
    _cleanup_dest(dest_dir, dest_acf, cancel_flag)
    is_cancel = "CANCELLED" in str(exc)
    print(json.dumps({"ok": False, "cancelled": is_cancel, "error": "Move cancelled." if is_cancel else str(exc)}))
    sys.exit(2 if is_cancel else 1)

lf_vdf = os.path.join(dest_lib, "libraryfolder.vdf")
lf_existed = os.path.exists(lf_vdf)
existing_lf_label, existing_lf_cid = _read_existing_lf_meta(lf_vdf)
eff_label = existing_lf_label or lib_label
eff_cid = existing_lf_cid or "0"
created_lf = False
tmp_vdf = vdf_path + f".tmp.{os.getpid()}" if vdf_path else ""
try:
    if not vdf_path:
        raise ValueError("it was not found")
    if vdf_path:
        if not os.path.isfile(vdf_path):
            raise FileNotFoundError(f"it was not found at {vdf_path}")
        bak = vdf_path + ".ally_companion.bak"
        if not os.path.isfile(bak):
            shutil.copy2(vdf_path, bak)
        with open(vdf_path, "rb") as vfh:
            vdf_before = vfh.read()
        vdf_obj = _parse_vdf(vdf_before.decode("utf-8"))
        libs = vdf_obj.get("libraryfolders")
        if not isinstance(libs, dict):
            raise ValueError("it is empty or damaged")
        src_norm = os.path.normcase(os.path.normpath(src_lib))
        dst_norm = os.path.normcase(os.path.normpath(dest_lib))
        dst_idx = None; max_idx = -1
        for k, v in libs.items():
            if str(k).isdigit():
                max_idx = max(max_idx, int(k))
                if isinstance(v, dict):
                    pnorm = os.path.normcase(os.path.normpath(v.get("path", "")))
                    if pnorm == src_norm and isinstance(v.get("apps"), dict):
                        v["apps"].pop(str(appid), None)
                    if pnorm == dst_norm:
                        dst_idx = k
        if dst_idx is None:
            dst_idx = str(max_idx + 1)
            libs[dst_idx] = {
                "path": dest_lib, "label": eff_label, "contentid": eff_cid, "totalsize": "0",
                "update_clean_bytes_tally": "0", "time_last_update_verified": str(int(time.time())), "apps": {},
            }
        else:
            existing_entry_lbl = str(libs[dst_idx].get("label") or "").strip()
            existing_entry_cid = str(libs[dst_idx].get("contentid") or "").strip()
            if existing_entry_lbl:
                eff_label = existing_entry_lbl
            if existing_entry_cid:
                eff_cid = existing_entry_cid
        if not isinstance(libs[dst_idx].get("apps"), dict):
            libs[dst_idx]["apps"] = {}
        libs[dst_idx]["apps"][str(appid)] = str(db)
        with open(tmp_vdf, "w", encoding="utf-8", newline="\n") as wf:
            wf.write(_dump_vdf(vdf_obj) + "\n")
            wf.flush()
            os.fsync(wf.fileno())
        with open(tmp_vdf, "r", encoding="utf-8") as rvf:
            ver_libs = _parse_vdf(rvf.read()).get("libraryfolders") or {}
        if not any(
            isinstance(vv, dict)
            and os.path.normcase(os.path.normpath(vv.get("path", ""))) == dst_norm
            and str(appid) in (vv.get("apps") or {})
            for vk, vv in ver_libs.items() if str(vk).isdigit()
        ):
            raise ValueError("Destination library or AppID missing after re-parsing written VDF")
        os.replace(tmp_vdf, vdf_path)
    if not lf_existed and not os.path.exists(lf_vdf):
        with open(lf_vdf, "w", encoding="utf-8", newline="\n") as lf:
            lf.write(f'"libraryfolder"\n{{\n\t"contentid"\t\t"{eff_cid}"\n\t"label"\t\t"{eff_label}"\n}}\n')
        created_lf = True
except Exception as exc:
    if tmp_vdf and os.path.isfile(tmp_vdf):
        try:
            os.remove(tmp_vdf)
        except OSError:
            pass
    if created_lf and os.path.isfile(lf_vdf):
        try:
            os.remove(lf_vdf)
        except OSError:
            pass
    _cleanup_dest(dest_dir, dest_acf, cancel_flag)
    print(json.dumps({"ok": False, "error": f"Steam's list of game folders could not be updated ({exc}). The original game was kept."}))
    sys.exit(1)

not_removed = _remove_moved_source(src_dir, acf_path, dest_dir, dest_acf, vdf_path, vdf_before)
if not_removed:
    print(json.dumps({"ok": False, "error": f"The original game was kept because {not_removed}."}))
    sys.exit(1)
if os.path.isfile(cancel_flag):
    try:
        os.remove(cancel_flag)
    except OSError:
        pass
print(json.dumps({
    "ok": True,
    "files": df,
    "bytes": db,
    "dest": dest_dir,
    "dest_library": dest_lib,
    "preserved_libraryfolder_vdf": bool(lf_existed),
    "source_cleanup_incomplete": os.path.isdir(src_dir),
}))
""" % (  # noqa: UP031
        json.dumps(target["install_dir"]),
        json.dumps(target["acf_path"]),
        json.dumps(target["library"]),
        json.dumps(dest_lib),
        json.dumps(str(appid)),
        json.dumps(steam_vdf_path),
        json.dumps(paths["cancel_flag"]),
    )
    )

    move_res = _run_transfer_with_progress(
        transport,
        async_move_py,
        operation="storage.move",
        game=target["name"],
        src_dir=target["install_dir"],
        acf_path=target["acf_path"],
        paths=paths,
        total_bytes=total_bytes,
        progress=progress,
        timeout=move_timeout,
        poll_interval_seconds=poll_interval_seconds,
        poll_timeout=poll_timeout,
    )
    out = _parse_move_command_result(move_res, default_error="Async Steam move failed")
    out.update(dest_meta)
    final_bytes = int(out.get("bytes") or total_bytes)
    if progress is not None and hasattr(progress, "update"):
        progress.update(
            pct=100.0,
            bytes_done=final_bytes,
            bytes_total=final_bytes,
            stage="completed",
            message=f"Moved {target['name']}. The copy was checked.",
        )
    elif callable(progress):
        progress(final_bytes, final_bytes)
    return out


def request_graceful_steam_shutdown(
    transport: HandheldTransport,
    wait_seconds: int = 15,
    *,
    poll_interval_ms: int = 500,
    timeout: int | None = None,
) -> dict:
    """Dispatch ``steam.exe -shutdown`` in interactive Session 1 via a temporary Scheduled Task and poll until exit.

    Never invokes ``taskkill /F`` or ``Stop-Process``.

    Args:
        transport: Active handheld transport.
        wait_seconds: Maximum seconds to poll for ``steam.exe`` and ``steamwebhelper.exe`` to exit cleanly.
        poll_interval_ms: Poll interval in milliseconds while waiting for Steam processes to close.
        timeout: Optional PowerShell execution timeout override in seconds.
    """
    eff_wait = max(1, int(wait_seconds))
    eff_poll_ms = max(100, int(poll_interval_ms))
    eff_timeout = int(timeout) if timeout is not None else (eff_wait + 15)

    ps = r"""
$ErrorActionPreference = 'Stop'
$waitSec = %d
$pollMs = %d

function Get-ActiveSteamNames {
    $found = @(Get-Process -Name steam,steamwebhelper,steamservice -ErrorAction SilentlyContinue | Select-Object -ExpandProperty ProcessName -Unique)
    return $found
}

$initial = @(Get-ActiveSteamNames)
if ($initial.Count -eq 0) {
    @{
        ok = $true
        already_closed = $true
        closed = $true
        elapsed_seconds = 0.0
        remaining_processes = @()
    } | ConvertTo-Json -Compress
    exit 0
}

$hasInteractiveClient = [bool]($initial | Where-Object { $_ -match '^(?i)(steam|steamwebhelper)$' })
$sw = [System.Diagnostics.Stopwatch]::StartNew()

if ($hasInteractiveClient) {
    $steamExe = (Get-Process -Name steam -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Path)
    if (-not $steamExe) {
        $hkcuExe = (Get-ItemProperty 'HKCU:\Software\Valve\Steam' -Name SteamExe -ErrorAction SilentlyContinue).SteamExe
        if ($hkcuExe -and (Test-Path -LiteralPath $hkcuExe)) { $steamExe = $hkcuExe }
    }
    if (-not $steamExe) {
        foreach ($cand in @(
            "${env:ProgramFiles(x86)}\Steam\steam.exe",
            "$env:ProgramFiles\Steam\steam.exe"
        )) {
            if ($cand -and (Test-Path -LiteralPath $cand)) { $steamExe = $cand; break }
        }
    }
    if (-not $steamExe) {
        @{
            ok = $false
            already_closed = $false
            closed = $false
            error = 'Could not locate steam.exe to request graceful shutdown.'
            remaining_processes = $initial
        } | ConvertTo-Json -Compress
        exit 0
    }

    $taskName = 'AllyCompanion_SteamShutdown_' + [guid]::NewGuid().ToString('N').Substring(0, 8)
    try {
        $action = New-ScheduledTaskAction -Execute $steamExe -Argument '-shutdown'
        $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
        Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Force | Out-Null
        Start-ScheduledTask -TaskName $taskName
        Start-Sleep -Milliseconds 750
    } finally {
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
    }
}

$remaining = @(Get-ActiveSteamNames)
while ($remaining.Count -gt 0 -and $sw.Elapsed.TotalSeconds -lt $waitSec) {
    Start-Sleep -Milliseconds $pollMs
    $remaining = @(Get-ActiveSteamNames)
}
$sw.Stop()
$closed = ($remaining.Count -eq 0)
@{
    ok = [bool]$closed
    already_closed = $false
    closed = [bool]$closed
    elapsed_seconds = [math]::Round($sw.Elapsed.TotalSeconds, 2)
    remaining_processes = @($remaining)
} | ConvertTo-Json -Compress
""" % (eff_wait, eff_poll_ms)  # noqa: UP031

    res = transport.run_powershell(ps, timeout=eff_timeout)
    if not res.ok or not res.stdout.strip():
        return {
            "ok": False,
            "closed": False,
            "error": (res.stderr or "Could not dispatch graceful Steam shutdown.").strip(),
            "remaining_processes": [],
        }
    try:
        parsed = json.loads(res.stdout)
    except json.JSONDecodeError:
        return {
            "ok": False,
            "closed": False,
            "error": "Unexpected output while checking Steam shutdown status.",
            "remaining_processes": [],
        }
    if not parsed.get("closed"):
        parsed.setdefault(
            "message",
            "Steam is still finishing background tasks. Close any open game or Steam dialog and retry.",
        )
    return parsed


def _build_cold_archive_transfer_script(
    *,
    src_dir: str,
    acf_path: str,
    src_lib: str,
    dest_lib: str,
    appid: str,
    vdf_path: str,
    mode: str,
    cancel_flag: str = "",
) -> str:
    """Build atomic Python script for Steam move, cold archive (remove from VDF), or archive restore (add to VDF)."""
    return (
        _STEAM_REMOTE_TRANSFER_PREAMBLE
        + r"""
src_dir = %s
acf_path = %s
src_lib = %s
dest_lib = %s
appid = %s
vdf_path = %s
mode = %s
cancel_flag = %s

folder_name = os.path.basename(os.path.normpath(src_dir))
if not folder_name or folder_name in (".", "..") or any(c in folder_name for c in ("/", "\\", ":", "\x00")):
    print(json.dumps({"ok": False, "preflight_refused": True, "error": f"Unsafe game folder name: {folder_name!r}"}))
    sys.exit(1)

src_common = os.path.abspath(os.path.join(src_lib, "steamapps", "common"))
src_abs = os.path.abspath(src_dir)
if os.path.commonpath([src_common, src_abs]) != src_common or src_abs == src_common:
    print(json.dumps({"ok": False, "preflight_refused": True, "error": "Source path is outside steamapps/common."}))
    sys.exit(1)

dest_sa = os.path.join(dest_lib, "steamapps")
dest_common = os.path.join(dest_sa, "common")
os.makedirs(dest_common, exist_ok=True)
dest_dir = os.path.join(dest_common, folder_name)
dest_acf = os.path.join(dest_sa, os.path.basename(acf_path))

if os.path.exists(dest_dir):
    suffix_hint = ". Remove or verify it before moving." if mode == "move" else ""
    print(json.dumps({"ok": False, "preflight_refused": True, "error": f"Destination folder already exists: {dest_dir}{suffix_hint}"}))
    sys.exit(1)
if not os.path.isdir(src_dir) or not os.path.isfile(acf_path):
    print(json.dumps({"ok": False, "preflight_refused": True, "error": "This game is no longer in Steam's folder on the handheld. Choose Refresh, then try again."}))
    sys.exit(1)

sf, sb = _scan(src_dir)
if sf == 0:
    print(json.dumps({"ok": False, "preflight_refused": True, "error": "Source game directory contains zero files."}))
    sys.exit(1)

dest_fs, dest_dtype, vol_lbl = _probe_vol(dest_lib)
lib_label = _sanitize_library_label(vol_lbl)

try:
    _copy_game(src_dir, dest_dir, dest_fs, dest_dtype, cancel_flag)
    if os.path.exists(cancel_flag):
        raise RuntimeError("CANCELLED")
    shutil.copy2(acf_path, dest_acf)
    df, db = _scan(dest_dir)
    if sf != df or sb != db or df == 0:
        raise RuntimeError(f"The copy does not match the original, so the original was kept. (Original: {sf} files, {sb} bytes. Copy: {df} files, {db} bytes.)")
except Exception as exc:
    _cleanup_dest(dest_dir, dest_acf, cancel_flag)
    is_cancel = "CANCELLED" in str(exc)
    print(json.dumps({"ok": False, "cancelled": is_cancel, "error": "Stopped." if is_cancel else str(exc)}))
    sys.exit(2 if is_cancel else 1)

lf_vdf = os.path.join(dest_lib, "libraryfolder.vdf")
lf_existed = os.path.exists(lf_vdf)
existing_lf_label, existing_lf_cid = _read_existing_lf_meta(lf_vdf)
eff_label = existing_lf_label or lib_label
eff_cid = existing_lf_cid or "0"
created_lf = False
tmp_vdf = vdf_path + f".tmp.{os.getpid()}" if vdf_path else ""
try:
    if not vdf_path:
        raise ValueError("it was not found")
    if not os.path.isfile(vdf_path):
        raise FileNotFoundError(f"it was not found at {vdf_path}")
    bak_path = vdf_path + ".ally_companion.bak"
    if not os.path.isfile(bak_path):
        shutil.copy2(vdf_path, bak_path)
    with open(vdf_path, "rb") as vfh:
        vdf_before = vfh.read()
    vdf_obj = _parse_vdf(vdf_before.decode("utf-8"))
    libs = vdf_obj.get("libraryfolders")
    if not isinstance(libs, dict):
        raise ValueError("it is empty or damaged")
    src_norm = os.path.normcase(os.path.normpath(src_lib))
    dst_norm = os.path.normcase(os.path.normpath(dest_lib))
    dst_idx = None
    max_idx = -1
    for k, v in libs.items():
        if str(k).isdigit():
            max_idx = max(max_idx, int(k))
            if isinstance(v, dict):
                pnorm = os.path.normcase(os.path.normpath(v.get("path", "")))
                if mode == "archive":
                    if isinstance(v.get("apps"), dict):
                        v["apps"].pop(str(appid), None)
                else:
                    if mode == "move" and pnorm == src_norm and isinstance(v.get("apps"), dict):
                        v["apps"].pop(str(appid), None)
                    if pnorm == dst_norm:
                        dst_idx = k
    if mode in ("move", "restore"):
        if dst_idx is None:
            dst_idx = str(max_idx + 1)
            libs[dst_idx] = {
                "path": dest_lib, "label": eff_label, "contentid": eff_cid, "totalsize": "0",
                "update_clean_bytes_tally": "0", "time_last_update_verified": str(int(time.time())), "apps": {},
            }
        else:
            existing_entry_lbl = str(libs[dst_idx].get("label") or "").strip()
            existing_entry_cid = str(libs[dst_idx].get("contentid") or "").strip()
            if existing_entry_lbl:
                eff_label = existing_entry_lbl
            if existing_entry_cid:
                eff_cid = existing_entry_cid
        if not isinstance(libs[dst_idx].get("apps"), dict):
            libs[dst_idx]["apps"] = {}
        libs[dst_idx]["apps"][str(appid)] = str(db)

    with open(tmp_vdf, "w", encoding="utf-8", newline="\n") as wf:
        wf.write(_dump_vdf(vdf_obj) + "\n")
        wf.flush()
        os.fsync(wf.fileno())

    with open(tmp_vdf, "r", encoding="utf-8") as rvf:
        ver_libs = _parse_vdf(rvf.read()).get("libraryfolders")
    if not isinstance(ver_libs, dict):
        raise ValueError("it was damaged after the change")
    if mode == "archive":
        for vk, vv in ver_libs.items():
            if str(vk).isdigit() and isinstance(vv, dict) and str(appid) in (vv.get("apps") or {}):
                raise ValueError("the game was still in it after the change")
    else:
        verified_dst = False
        for vk, vv in ver_libs.items():
            if str(vk).isdigit() and isinstance(vv, dict):
                vp = os.path.normcase(os.path.normpath(vv.get("path", "")))
                vapps = vv.get("apps") if isinstance(vv.get("apps"), dict) else {}
                if vp == dst_norm and str(appid) in vapps:
                    verified_dst = True
                if mode == "move" and vp == src_norm and vp != dst_norm and str(appid) in vapps:
                    raise ValueError("Source library still retained AppID after VDF update")
        if not verified_dst:
            err_m = "Destination library or AppID missing after re-parsing written VDF" if mode == "move" else "Restored AppID missing in libraryfolders.vdf verification"
            raise ValueError(err_m)
    os.replace(tmp_vdf, vdf_path)

    if mode in ("move", "restore") and not lf_existed and not os.path.exists(lf_vdf):
        with open(lf_vdf, "w", encoding="utf-8", newline="\n") as lf:
            lf.write(f'"libraryfolder"\n{{\n\t"contentid"\t\t"{eff_cid}"\n\t"label"\t\t"{eff_label}"\n}}\n')
        created_lf = True
except Exception as exc:
    if tmp_vdf and os.path.isfile(tmp_vdf):
        try:
            os.remove(tmp_vdf)
        except OSError:
            pass
    if created_lf and os.path.isfile(lf_vdf):
        try:
            os.remove(lf_vdf)
        except OSError:
            pass
    _cleanup_dest(dest_dir, dest_acf, cancel_flag)
    print(json.dumps({"ok": False, "error": f"Steam's list of game folders could not be updated ({exc}). The original game was kept."}))
    sys.exit(1)

not_removed = _remove_moved_source(src_dir, acf_path, dest_dir, dest_acf, vdf_path, vdf_before)
if not_removed:
    print(json.dumps({"ok": False, "error": f"The original game was kept because {not_removed}."}))
    sys.exit(1)
if os.path.isfile(cancel_flag):
    try:
        os.remove(cancel_flag)
    except OSError:
        pass
res_payload = {
    "ok": True,
    "files": df,
    "bytes": db,
    "dest": dest_dir,
    "dest_library": dest_lib,
    "preserved_libraryfolder_vdf": bool(lf_existed),
    "source_cleanup_incomplete": os.path.isdir(src_dir),
}
if mode != "move":
    res_payload["mode"] = mode
print(json.dumps(res_payload))
""" % (  # noqa: UP031
        json.dumps(src_dir),
        json.dumps(acf_path),
        json.dumps(src_lib),
        json.dumps(dest_lib),
        json.dumps(str(appid)),
        json.dumps(vdf_path),
        json.dumps(mode),
        json.dumps(cancel_flag),
    )
    )


def preview_or_archive_steam_game(
    transport: HandheldTransport,
    *,
    appid: str,
    archive_drive_letter: str,
    dry_run: bool = True,
    preferred_data_root: str = "",
    archive_root_override: str = "",
    progress: Any | None = None,
    poll_interval_seconds: float = 1.0,
    move_timeout: int = DEFAULT_ASYNC_MOVE_TIMEOUT_SECONDS,
    probe_timeout: int = 45,
    proc_timeout: int = 10,
) -> dict:
    """Preview or cold-archive an active Steam game to ``<Drive>:\\SteamArchive`` outside active Steam updates."""
    clean_appid = assert_safe_steam_appid(appid)
    arch_letter = assert_safe_drive_letter(archive_drive_letter)
    hw = detect_hardware_profile(transport)
    inv = list_installed_games(transport, preferred_data_root=preferred_data_root)

    target = next(
        (g for g in inv["games"] if g["id"] == clean_appid and g.get("store") == "steam"),
        None,
    )
    if not target:
        raise SafetyViolationError("This game is no longer in Steam on the handheld. Choose Refresh, then try again.")

    arch_vol = next((v for v in inv["volumes"] if v["letter"].upper() == arch_letter), None)
    if not arch_vol:
        raise SafetyViolationError(f"Drive {arch_letter}: was not found. If it is a memory card, check that it is in the handheld.")

    validate_single_folder_name(target.get("installdir") or Path(target["install_dir"]).name, "game folder")
    _validate_target_path_allow_posix(target["install_dir"])

    archive_lib = archive_root_override.strip() or f"{arch_letter}:\\SteamArchive"
    _validate_target_path_allow_posix(archive_lib)
    active_norms = {lib.rstrip("\\/").lower() for lib in inv.get("steam_libraries", [])}
    if archive_lib.rstrip("\\/").lower() in active_norms:
        raise SafetyViolationError(f"{archive_lib} is one of Steam's own game folders, so it can't hold archived games.")

    procs = _query_running_process_exes(transport, timeout=proc_timeout)
    actual_bytes = _probe_remote_steam_source(
        transport,
        install_dir=target["install_dir"],
        acf_path=target.get("acf_path", ""),
        game_name=target["name"],
        fallback_bytes=int(target.get("size_bytes") or 0),
        timeout=probe_timeout,
    )
    check = validate_storage_move(
        store_type="steam",
        dest_fs=arch_vol.get("fs", ""),
        running_processes=procs,
        transfer_bytes=actual_bytes,
        dest_free_bytes=int(arch_vol.get("free_bytes") or 0),
        hardware_model=_effective_storage_hardware_model(hw),
    )
    dest_meta = _build_dest_volume_metadata(arch_vol, arch_letter)

    if dry_run:
        return {
            "dry_run": True,
            "action": "archive",
            "appid": clean_appid,
            "game": target["name"],
            "from": target["library"],
            "to": archive_lib,
            "archive_drive": arch_letter,
            **dest_meta,
            "size_gb": round(actual_bytes / (1024**3), 2),
            "size_bytes": actual_bytes,
            "advisories": check["advisories"],
            "safety_steps": list(ARCHIVE_STEPS),
        }

    paths = _transfer_paths(archive_lib, target.get("installdir") or Path(target["install_dir"]).name, clean_appid)
    script = _build_cold_archive_transfer_script(
        src_dir=target["install_dir"],
        acf_path=target["acf_path"],
        src_lib=target["library"],
        dest_lib=archive_lib,
        appid=clean_appid,
        vdf_path=_require_steam_vdf_path_from_inventory(inv),
        mode="archive",
        cancel_flag=paths["cancel_flag"],
    )
    if progress is None:
        with device_operation(transport, "storage.archive"):
            res = transport.run_python(script, timeout=move_timeout)
    else:
        progress.update(
            bytes_done=0, bytes_total=max(1, actual_bytes), stage="copying", message=f"Copying {target['name']} to {archive_lib}"
        )
        res = _run_transfer_with_progress(
            transport,
            script,
            operation="storage.archive",
            game=target["name"],
            src_dir=target["install_dir"],
            acf_path=target["acf_path"],
            paths=paths,
            total_bytes=max(1, actual_bytes),
            progress=progress,
            timeout=move_timeout,
            poll_interval_seconds=poll_interval_seconds,
        )
    out = _parse_move_command_result(res, default_error="Cold archive failed")
    if progress is not None:
        progress.update(pct=100.0, stage="completed", message=f"Archived {target['name']}. Restore it here whenever you want to play.")
    out["game"] = target["name"]
    out["appid"] = clean_appid
    out.update(dest_meta)
    return out


def preview_or_restore_archived_game(
    transport: HandheldTransport,
    *,
    appid: str,
    dest_drive_letter: str = "C",
    dry_run: bool = True,
    preferred_data_root: str = "",
    dest_library_override: str = "",
    progress: Any | None = None,
    poll_interval_seconds: float = 1.0,
    move_timeout: int = DEFAULT_ASYNC_MOVE_TIMEOUT_SECONDS,
    probe_timeout: int = 45,
    proc_timeout: int = 10,
) -> dict:
    """Preview or restore a cold-archived Steam game back to an active Steam library with parity & VDF registration."""
    clean_appid = assert_safe_steam_appid(appid)
    dest_letter = assert_safe_drive_letter(dest_drive_letter)
    hw = detect_hardware_profile(transport)
    inv = list_installed_games(transport, preferred_data_root=preferred_data_root)

    if any(g["id"] == clean_appid and g.get("store") == "steam" for g in inv["games"]):
        raise SafetyViolationError("This game is already installed in Steam.")

    target = next(
        (g for g in inv["games"] if g["id"] == clean_appid and g.get("store") == "steam_archived"),
        None,
    )
    if not target:
        raise SafetyViolationError("This game was not found among the archived games. Choose Refresh, then try again.")

    dest_vol = next((v for v in inv["volumes"] if v["letter"].upper() == dest_letter), None)
    if not dest_vol:
        raise SafetyViolationError(f"Drive {dest_letter}: was not found. If it is a memory card, check that it is in the handheld.")

    validate_single_folder_name(target.get("installdir") or Path(target["install_dir"]).name, "game folder")
    _validate_target_path_allow_posix(target["install_dir"])

    if dest_library_override.strip():
        dest_lib = dest_library_override.strip()
    else:
        existing_dest_lib = next(
            (lib for lib in inv.get("steam_libraries", []) if lib.upper().startswith(f"{dest_letter}:\\")),
            "",
        )
        steam_root = str(inv.get("steam_path") or "").strip()
        if existing_dest_lib:
            dest_lib = existing_dest_lib
        elif steam_root and steam_root.upper().startswith(f"{dest_letter}:\\"):
            dest_lib = steam_root
        else:
            dest_lib = f"{dest_letter}:\\SteamLibrary"
    dest_lib = _validate_steam_library_root(dest_lib)

    procs = _query_running_process_exes(transport, timeout=proc_timeout)
    actual_bytes = _probe_remote_steam_source(
        transport,
        install_dir=target["install_dir"],
        acf_path=target.get("acf_path", ""),
        game_name=target["name"],
        fallback_bytes=int(target.get("size_bytes") or 0),
        timeout=probe_timeout,
    )
    check = validate_storage_move(
        store_type="steam_archived",
        dest_fs=dest_vol.get("fs", ""),
        running_processes=procs,
        transfer_bytes=actual_bytes,
        dest_free_bytes=int(dest_vol.get("free_bytes") or 0),
        hardware_model=_effective_storage_hardware_model(hw),
    )
    dest_meta = _build_dest_volume_metadata(dest_vol, dest_letter)

    if dry_run:
        return {
            "dry_run": True,
            "action": "restore",
            "appid": clean_appid,
            "game": target["name"],
            "from": target["library"],
            "to": dest_lib,
            "dest_drive": dest_letter,
            **dest_meta,
            "size_gb": round(actual_bytes / (1024**3), 2),
            "size_bytes": actual_bytes,
            "advisories": check["advisories"],
            "safety_steps": list(RESTORE_ARCHIVE_STEPS),
        }

    paths = _transfer_paths(dest_lib, target.get("installdir") or Path(target["install_dir"]).name, clean_appid)
    script = _build_cold_archive_transfer_script(
        src_dir=target["install_dir"],
        acf_path=target["acf_path"],
        src_lib=target["library"],
        dest_lib=dest_lib,
        appid=clean_appid,
        vdf_path=_require_steam_vdf_path_from_inventory(inv),
        mode="restore",
        cancel_flag=paths["cancel_flag"],
    )
    if progress is None:
        with device_operation(transport, "storage.restore_archive"):
            res = transport.run_python(script, timeout=move_timeout)
    else:
        progress.update(
            bytes_done=0, bytes_total=max(1, actual_bytes), stage="copying", message=f"Copying {target['name']} to {dest_lib}"
        )
        res = _run_transfer_with_progress(
            transport,
            script,
            operation="storage.restore_archive",
            game=target["name"],
            src_dir=target["install_dir"],
            acf_path=target["acf_path"],
            paths=paths,
            total_bytes=max(1, actual_bytes),
            progress=progress,
            timeout=move_timeout,
            poll_interval_seconds=poll_interval_seconds,
        )
    out = _parse_move_command_result(res, default_error="Archive restore failed")
    if progress is not None:
        progress.update(pct=100.0, stage="completed", message=f"{target['name']} is back in Steam.")
    out["game"] = target["name"]
    out["appid"] = clean_appid
    out.update(dest_meta)
    return out
