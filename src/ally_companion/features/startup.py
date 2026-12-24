"""Reversible per-user Windows sign-in startup trim backed by HKCU StartupApproved\\Run."""

from __future__ import annotations

import json
import os
import re
import struct
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ally_companion.safety import (
    SafetyViolationError,
    epoch_to_local_iso,
    local_iso_now,
    lost_connection,
)
from ally_companion.transport.base import HandheldTransport

HKCU_RUN_SUBKEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
HKCU_STARTUP_APPROVED_RUN_SUBKEY = (
    r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
)
LOCAL_BACKUP_FILENAME = "startup_approved_backup.json"

# 100-nanosecond intervals between Windows FILETIME epoch (1601-01-01) and Unix epoch (1970-01-01).
_FILETIME_UNIX_EPOCH_TICKS = 116_444_736_000_000_000
_FILETIME_TICKS_PER_SECOND = 10_000_000
_STARTUP_APPROVED_RECORD_BYTES = 12

PROTECTED_STARTUP_PREFIXES: tuple[str, ...] = (
    "armourycrate",
    "asus",
    "rogscreenmanager",
    "acpowernotification",
    "legionspace",
    "msicenter",
    "windowsdefender",
    "securityhealth",
    "tailscale",
    "allycompanion",
    "ally-companion",
)

_PROTECTED_STARTUP_VENDOR_SUBPATHS: tuple[str, ...] = (
    "windows",
    r"programdata\ssh",
    r"program files\asus",
    r"program files (x86)\asus",
    r"program files\lenovo\legionspace",
    r"program files (x86)\lenovo\legionspace",
    r"program files\msi",
    r"program files (x86)\msi",
)

_CMD_EXE_TOKEN_RE = re.compile(
    r'^\s*(?:"([^"]+)"|([^\r\n"]*?\.exe)(?=\s|$)|(\S+))',
    re.IGNORECASE,
)

_KNOWN_STARTUP_RULES: tuple[tuple[str, str, dict[str, Any]], ...] = (
    (
        "exact",
        "steam",
        {
            "display_name": "Steam",
            "description": "Steam client and Big Picture mode launcher.",
            "recommended_trim": False,
            "note": "Keep enabled if you launch into Steam",
        },
    ),
    (
        "exact",
        "epicgameslauncher",
        {
            "display_name": "Epic Games Launcher",
            "description": (
                "Epic Games Store background client; opens automatically when starting an Epic game."
            ),
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in; launches on demand when starting an Epic title.",
        },
    ),
    (
        "exact",
        "eadm",
        {
            "display_name": "EA App",
            "description": (
                "EA background launcher; opens automatically when starting an EA game."
            ),
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in; starts on demand for EA titles.",
        },
    ),
    (
        "exact",
        "eadesktop",
        {
            "display_name": "EA App",
            "description": (
                "EA background launcher; opens automatically when starting an EA game."
            ),
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in; starts on demand for EA titles.",
        },
    ),
    (
        "exact",
        "battle.net",
        {
            "display_name": "Battle.net",
            "description": (
                "Blizzard Battle.net launcher; only needed while playing or updating Battle.net games."
            ),
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in; open manually when playing Battle.net titles.",
        },
    ),
    (
        "prefix",
        "ubisoft",
        {
            "display_name": "Ubisoft Connect",
            "description": (
                "Ubisoft Connect background client; opens automatically when an Ubisoft game starts."
            ),
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in; launches on demand for Ubisoft games.",
        },
    ),
    (
        "prefix",
        "gog",
        {
            "display_name": "GOG Galaxy",
            "description": "GOG Galaxy store launcher and cloud-save client.",
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in unless you use GOG cloud sync at every boot.",
        },
    ),
    (
        "exact",
        "discord",
        {
            "display_name": "Discord",
            "description": (
                "Voice chat and overlay client that keeps background renderer processes resident."
            ),
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in to save memory and battery; open when needed.",
        },
    ),
    (
        "exact",
        "onedrive",
        {
            "display_name": "Microsoft OneDrive",
            "description": (
                "Cloud folder sync client; background syncing during gameplay can use CPU and Wi-Fi."
            ),
            "recommended_trim": True,
            "note": "Turn off at sign-in if you do not sync Desktop or Documents on this handheld.",
        },
    ),
    (
        "prefix",
        "microsoftedgeautolaunch",
        {
            "display_name": "Microsoft Edge Prelaunch",
            "description": "Preloads Microsoft Edge background processes at Windows sign-in.",
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in; Microsoft Edge still opens normally when launched.",
        },
    ),
    (
        "exact",
        "spotify",
        {
            "display_name": "Spotify",
            "description": "Spotify desktop music streaming app.",
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in; open manually when listening to music.",
        },
    ),
    (
        "prefix",
        "spotify",
        {
            "display_name": "Spotify",
            "description": "Spotify desktop music streaming app.",
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in; open manually when listening to music.",
        },
    ),
    (
        "prefix",
        "teams",
        {
            "display_name": "Microsoft Teams",
            "description": "Work chat and meeting app that stays resident in the background.",
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in to free memory for games.",
        },
    ),
    (
        "prefix",
        "msteams",
        {
            "display_name": "Microsoft Teams",
            "description": "Work chat and meeting app that stays resident in the background.",
            "recommended_trim": True,
            "note": "Safe to turn off at sign-in to free memory for games.",
        },
    ),
)

_LIST_USER_STARTUP_REMOTE_PY = r"""
import json
import os
try:
    import winreg
except ImportError:
    winreg = None

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def _backup_file_path():
    appdata = os.environ.get("APPDATA") or ""
    if not appdata:
        user_prof = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        appdata = os.path.join(user_prof, "AppData", "Roaming")
    return os.path.join(appdata, "AllyCompanion", "startup_approved_backup.json")


def _list_startup():
    if winreg is None:
        return {"ok": False, "error": "winreg is unavailable on this platform."}

    run_items = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as rk:
            idx = 0
            while True:
                try:
                    v_name, v_data, v_type = winreg.EnumValue(rk, idx)
                    idx += 1
                except OSError:
                    break
                if not v_name:
                    continue
                run_items.append({
                    "name": str(v_name),
                    "command": str(v_data or ""),
                    "reg_type": int(v_type),
                })
    except FileNotFoundError:
        pass
    except OSError as exc:
        return {"ok": False, "error": f"Could not read HKCU Run key: {exc}"}

    approved_map = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_READ) as ak:
            idx = 0
            while True:
                try:
                    v_name, v_data, v_type = winreg.EnumValue(ak, idx)
                    idx += 1
                except OSError:
                    break
                if not v_name:
                    continue
                if isinstance(v_data, (bytes, bytearray)):
                    approved_map[str(v_name)] = {
                        "hex": bytes(v_data).hex(),
                        "reg_type": int(v_type),
                    }
    except FileNotFoundError:
        pass
    except OSError as exc:
        return {"ok": False, "error": f"Could not read HKCU StartupApproved key: {exc}"}

    bpath = _backup_file_path()
    return {
        "ok": True,
        "run_items": run_items,
        "approved_values": approved_map,
        "has_backup": os.path.isfile(bpath),
        "backup_path": bpath,
    }


print(json.dumps(_list_startup()))
"""

# Backup schema 2 records each entry this app changes: its original value and the value(s) the app
# wrote. Restore only reverts entries that still hold the app's value.
_STARTUP_REMOTE_COMMON = r"""
import hashlib
import json
import os
import re
try:
    import winreg
except ImportError:
    winreg = None

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def _backup_file_path():
    appdata = os.environ.get("APPDATA") or ""
    if not appdata:
        user_prof = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        appdata = os.path.join(user_prof, "AppData", "Roaming")
    return os.path.join(appdata, "AllyCompanion", "startup_approved_backup.json")


def _extract_cmd_exe_and_stem(cmd_str):
    m = re.match(
        r'^\s*(?:"([^"]+)"|([^\r\n"]*?\.exe)(?=\s|$)|(\S+))',
        str(cmd_str or ""),
        re.IGNORECASE,
    )
    if not m:
        return "", ""
    exe_raw = (m.group(1) or m.group(2) or m.group(3) or "").strip().replace("/", "\\")
    for nt_pref in ("\\\\?\\", "\\??\\"):
        if exe_raw.startswith(nt_pref):
            exe_raw = exe_raw[len(nt_pref):]
    leaf = exe_raw.rsplit("\\", 1)[-1].strip().lower()
    if leaf.endswith(".exe"):
        leaf = leaf[:-4]
    return exe_raw, leaf


def _expand_win_env_prefix(exe_raw):
    s = str(exe_raw or "").strip().replace("/", "\\")
    if not s:
        return ""
    low = s.lower()
    for token, repl in (
        ("%programfiles(x86)%", "C:\\Program Files (x86)"),
        ("%programfiles%", "C:\\Program Files"),
        ("%programw6432%", "C:\\Program Files"),
        ("%systemroot%", "C:\\Windows"),
        ("%windir%", "C:\\Windows"),
        ("%programdata%", "C:\\ProgramData"),
        ("%systemdrive%", "C:"),
    ):
        if low == token or low.startswith(token + "\\"):
            s = repl + s[len(token):]
            break
    if "%" in s:
        s = os.path.expandvars(s).replace("/", "\\")
    for nt_pref in ("\\\\?\\", "\\??\\"):
        if s.startswith(nt_pref):
            s = s[len(nt_pref):]
    return s


def _is_protected_vendor_path(exe_raw):
    import ntpath as _ntpath

    norm_exe = _expand_win_env_prefix(exe_raw)
    if not norm_exe or not re.match(r"^[A-Za-z]:\\", norm_exe):
        return False
    raw_segs = [s for s in norm_exe.split("\\") if s]
    if len(raw_segs) < 2:
        return False
    cleaned_segs = []
    for s in raw_segs[1:]:
        if s in (".", ".."):
            cleaned_segs.append(s)
        else:
            trimmed = s.rstrip(". ")
            if not trimmed:
                return True
            cleaned_segs.append(trimmed)
    collapsed = _ntpath.normpath(raw_segs[0] + "\\" + "\\".join(cleaned_segs))
    segs = [s.rstrip(". ").lower() for s in collapsed.split("\\") if s]
    if ".." in segs:
        return True
    if len(segs) < 2:
        return False
    rel = "\\".join(segs[1:])
    for v_sub in (
        "windows",
        "programdata\\ssh",
        "program files\\asus",
        "program files (x86)\\asus",
        "program files\\lenovo\\legionspace",
        "program files (x86)\\lenovo\\legionspace",
        "program files\\msi",
        "program files (x86)\\msi",
    ):
        if rel == v_sub or rel.startswith(v_sub + "\\"):
            return True
    if re.match(
        r"^(?:(?:window|winnt)[a-z0-9_$-]*~\d+|progra[a-z0-9_$-]*~\d+\\(?:ssh|asus|msi|lenovo\\(?:legionspace|legion[a-z0-9_$-]*~\d+)))(?:\\|$)",
        rel,
    ):
        return True
    return False


def _is_protected(name_str, cmd_str, prefixes):
    n_low = str(name_str or "").strip().lower()
    n_compact = re.sub(r"[\s_-]+", "", n_low)
    exe_raw, c_stem = _extract_cmd_exe_and_stem(cmd_str)
    c_compact = re.sub(r"[\s_-]+", "", c_stem)
    for pref in prefixes:
        p_low = str(pref or "").lower()
        p_compact = re.sub(r"[\s_-]+", "", p_low)
        if n_low.startswith(p_low) or (p_compact and n_compact.startswith(p_compact)):
            return True
        if c_stem and (c_stem.startswith(p_low) or (p_compact and c_compact.startswith(p_compact))):
            return True
    return _is_protected_vendor_path(exe_raw)


def _atomic_write_json(target_path, data_obj):
    parent = os.path.dirname(target_path)
    os.makedirs(parent, exist_ok=True)
    tmp_path = f"{target_path}.{os.getpid()}.tmp"
    payload_txt = json.dumps(data_obj, indent=2)
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(payload_txt)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_path)
    except BaseException:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _device_id():
    # One-way hash of the Windows install and user, so a mirror is never applied to another handheld.
    try:
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Cryptography",
            0,
            winreg.KEY_READ | getattr(winreg, "KEY_WOW64_64KEY", 0x0100),
        ) as mk:
            guid = str(winreg.QueryValueEx(mk, "MachineGuid")[0]).strip().lower()
    except Exception:
        return ""
    if not guid:
        return ""
    user = (os.environ.get("USERPROFILE") or os.path.expanduser("~")).strip().lower()
    return hashlib.sha256(f"ally-companion-startup|{guid}|{user}".encode("utf-8")).hexdigest()[:32]


def _check_hex_record(meta, hex_key):
    bytes.fromhex(str(meta[hex_key]))
    int(meta.get("reg_type", 3))


def _validate_backup(obj):
    # Raises ValueError unless obj is a complete schema 1 or schema 2 startup backup.
    if not isinstance(obj, dict):
        raise ValueError("backup is not an object")
    try:
        if int(obj.get("schema_version", 1)) < 2:
            for meta in obj["values"].values():
                _check_hex_record(meta, "hex")
            return obj
        for meta in obj["entries"].values():
            if meta["original_present"]:
                _check_hex_record(meta, "original_hex")
            for raw_hex in meta["applied"]:
                bytes.fromhex(raw_hex)
        legacy = obj.get("legacy")
        if legacy is not None:
            for meta in legacy["values"].values():
                _check_hex_record(meta, "hex")
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"backup record is malformed: {exc!r}") from exc
    return obj


def _read_run_entries():
    out = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_READ) as rk:
            idx = 0
            while True:
                try:
                    v_name, v_data, _ = winreg.EnumValue(rk, idx)
                    idx += 1
                except OSError:
                    break
                if v_name:
                    out[str(v_name)] = str(v_data or "")
    except FileNotFoundError:
        pass
    return out


def _read_approved_values():
    # {lowercase name: (name, hex, reg_type)}
    out = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_READ) as ak:
            idx = 0
            while True:
                try:
                    v_name, v_data, v_type = winreg.EnumValue(ak, idx)
                    idx += 1
                except OSError:
                    break
                if v_name and isinstance(v_data, (bytes, bytearray)):
                    out[str(v_name).lower()] = (str(v_name), bytes(v_data).hex(), int(v_type))
    except FileNotFoundError:
        pass
    return out


def _legacy_original(legacy, name):
    # A schema 1 baseline's (known, hex_or_None, reg_type) for one startup entry.
    if not isinstance(legacy, dict):
        return False, None, 3
    low = name.lower()
    for v_name, meta in legacy["values"].items():
        if str(v_name).lower() == low:
            return True, str(meta["hex"]).lower(), int(meta.get("reg_type", 3))
    known = low in {str(n).lower() for n in legacy.get("run_entries_at_capture") or []}
    return known, None, 3
"""

_SET_STARTUP_REMOTE_BODY = _STARTUP_REMOTE_COMMON + r"""

def _apply(req):
    if winreg is None:
        return {"ok": False, "error_code": "platform", "error": "winreg is unavailable."}

    req_name = str(req["name"]).strip()
    prefixes = tuple(req["protected_prefixes"])
    if _is_protected(req_name, "", prefixes):
        return {
            "ok": False,
            "error_code": "protected",
            "error": f"Startup item {req_name!r} is protected and cannot be modified.",
        }

    try:
        run_entries = _read_run_entries()
        approved = _read_approved_values()
    except OSError as exc:
        return {"ok": False, "error_code": "io", "error": f"Could not read HKCU startup keys: {exc}"}

    canonical_name = req_name if req_name in run_entries else ""
    if not canonical_name:
        canonical_name = next((n for n in run_entries if n.lower() == req_name.lower()), "")
    if not canonical_name:
        return {
            "ok": False,
            "error_code": "not_found",
            "error": f"Startup entry {req_name!r} was not found in HKCU Run.",
        }

    if _is_protected(canonical_name, run_entries[canonical_name], prefixes):
        return {
            "ok": False,
            "error_code": "protected",
            "error": f"Startup item {canonical_name!r} belongs to a protected component.",
        }

    bpath = _backup_file_path()
    backup_created = not os.path.isfile(bpath)
    backup = None
    if not backup_created:
        try:
            with open(bpath, "r", encoding="utf-8") as bfh:
                backup = _validate_backup(json.loads(bfh.read()))
        except (OSError, ValueError) as exc:
            return {
                "ok": False,
                "error_code": "corrupt_backup",
                "error": f"Existing startup backup {bpath} could not be read safely, so nothing was changed: {exc}",
            }
    if backup is None or int(backup.get("schema_version", 1)) < 2:
        backup = {
            "schema_version": 2,
            "created_at": str(req["created_at"]),
            "registry_key": "HKCU\\" + APPROVED_KEY,
            "entries": {},
            "legacy": backup,
        }
    backup["device_id"] = _device_id()

    new_hex = str(req["new_hex"]).lower()
    cur = approved.get(canonical_name.lower())
    cur_hex = cur[1] if cur else None
    entries = backup["entries"]
    entry_key = next((n for n in entries if n.lower() == canonical_name.lower()), canonical_name)
    entry = entries.get(entry_key)
    if entry is not None and cur_hex in entry["applied"]:
        # Still our value. Keep it listed until the write lands, in case that write fails.
        entry["applied"] = [cur_hex, new_hex]
    else:
        known, orig_hex, orig_type = (False, None, 3)
        if entry is None:
            known, orig_hex, orig_type = _legacy_original(backup.get("legacy"), canonical_name)
        if not known:
            orig_hex, orig_type = (cur[1], cur[2]) if cur else (None, 3)
        entry = {
            "original_present": orig_hex is not None,
            "original_hex": orig_hex,
            "reg_type": orig_type,
            "applied": [new_hex],
        }
    entries[entry_key] = entry
    _atomic_write_json(bpath, backup)

    access_mask = winreg.KEY_SET_VALUE | winreg.KEY_READ
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, access_mask) as ak:
        winreg.SetValueEx(ak, canonical_name, 0, winreg.REG_BINARY, bytes.fromhex(new_hex))

    return {
        "ok": True,
        "name": canonical_name,
        "enabled": bool(req["enabled"]),
        "approved_hex": new_hex,
        "backup_created": backup_created,
        "backup_path": bpath,
        "device_id": backup["device_id"],
        "baseline": backup,
    }


print(json.dumps(_apply(REQ)))
"""

_RESTORE_STARTUP_REMOTE_BODY = _STARTUP_REMOTE_COMMON + r"""

def _build_restore_plan(backup, run_entries, approved, prefixes):
    # Returns ({name: (hex_or_None, reg_type)}, [names left alone]).
    is_v1 = int(backup.get("schema_version", 1)) < 2
    entries = {} if is_v1 else backup["entries"]
    legacy = backup if is_v1 else backup.get("legacy")
    plan = {}
    skipped = []
    for name, entry in entries.items():
        cur = approved.get(name.lower())
        if cur is None or cur[1] not in entry["applied"]:
            skipped.append(name)
            continue
        plan[cur[0]] = (entry["original_hex"] if entry["original_present"] else None, entry.get("reg_type", 3))

    # Schema 1 did not record which entries the app changed. Only touch unprotected entries that
    # existed when it was captured and that are still installed; never entries added later.
    done = {n.lower() for n in entries}
    for name, command in run_entries.items():
        known, orig_hex, orig_type = _legacy_original(legacy, name)
        if name.lower() in done or not known:
            continue
        cur = approved.get(name.lower())
        cur_hex = cur[1] if cur else None
        if cur_hex == orig_hex or _is_protected(name, command, prefixes):
            continue
        plan[cur[0] if cur else name] = (orig_hex, orig_type)
    return plan, skipped


def _restore(req):
    if winreg is None:
        return {"ok": False, "error_code": "platform", "error": "winreg is unavailable."}

    bpath = _backup_file_path()
    device_id = _device_id()
    backup = None
    source = bpath
    on_device = os.path.isfile(bpath)
    try:
        if on_device:
            with open(bpath, "r", encoding="utf-8") as fh:
                backup = _validate_backup(json.loads(fh.read()))
        elif req.get("fallback_baseline") is not None:
            backup = _validate_backup(req["fallback_baseline"])
            source = "local_mirror"
    except (OSError, ValueError) as exc:
        return {
            "ok": False,
            "error_code": "corrupt_backup",
            "error": f"Startup backup {source} could not be read safely, so nothing was changed: {exc}",
        }

    if backup is None:
        return {
            "ok": False,
            "error_code": "no_backup",
            "error": "Nothing to restore: Ally Companion has no saved startup changes on this handheld.",
            "device_id": device_id,
        }
    if not on_device and (not device_id or backup.get("device_id") != device_id):
        return {
            "ok": False,
            "error_code": "device_mismatch",
            "error": "The saved startup backup belongs to a different handheld, so nothing was changed.",
        }

    try:
        plan, skipped = _build_restore_plan(
            backup, _read_run_entries(), _read_approved_values(), tuple(req["protected_prefixes"])
        )
    except OSError as exc:
        return {"ok": False, "error_code": "io", "error": f"Could not read HKCU startup keys: {exc}"}

    restored_names = []
    deleted_names = []
    if plan:
        access_mask = winreg.KEY_READ | winreg.KEY_SET_VALUE
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, access_mask) as ak:
            for name, (orig_hex, reg_type) in plan.items():
                if orig_hex is None:
                    winreg.DeleteValue(ak, name)
                    deleted_names.append(name)
                else:
                    winreg.SetValueEx(ak, name, 0, int(reg_type), bytes.fromhex(orig_hex))
                    restored_names.append(name)

    if on_device:
        # Retire the baseline (kept as one inactive copy) so it can never be applied twice.
        os.replace(bpath, bpath + ".restored")

    return {
        "ok": True,
        "device_id": device_id,
        "backup_source": source,
        "backup_path": bpath,
        "restored_values": sorted(restored_names),
        "deleted_values": sorted(deleted_names),
        "skipped_values": sorted(skipped),
        "restored_count": len(restored_names),
        "deleted_count": len(deleted_names),
    }


print(json.dumps(_restore(REQ)))
"""


def _extract_command_executable_path(command: str) -> str:
    match = _CMD_EXE_TOKEN_RE.match(command or "")
    if not match:
        return ""
    raw_exe = (match.group(1) or match.group(2) or match.group(3) or "").strip().replace("/", "\\")
    for nt_prefix in ("\\\\?\\", "\\??\\"):
        raw_exe = raw_exe.removeprefix(nt_prefix)
    return raw_exe


def _extract_command_executable_stem(command: str) -> str:
    raw_exe = _extract_command_executable_path(command)
    if not raw_exe:
        return ""
    leaf = raw_exe.rsplit("\\", 1)[-1].strip().lower()
    return leaf.removesuffix(".exe")


_WIN_ENV_VENDOR_PREFIX_MAP: tuple[tuple[str, str], ...] = (
    ("%programfiles(x86)%", r"C:\Program Files (x86)"),
    ("%programfiles%", r"C:\Program Files"),
    ("%programw6432%", r"C:\Program Files"),
    ("%systemroot%", r"C:\Windows"),
    ("%windir%", r"C:\Windows"),
    ("%programdata%", r"C:\ProgramData"),
    ("%systemdrive%", "C:"),
)


def _normalize_vendor_command_path(raw_exe: str) -> str:
    cand = (raw_exe or "").strip().replace("/", "\\")
    if not cand:
        return ""
    low = cand.lower()
    for token, repl in _WIN_ENV_VENDOR_PREFIX_MAP:
        if low == token or low.startswith(f"{token}\\"):
            cand = f"{repl}{cand[len(token):]}"
            break
    for nt_prefix in ("\\\\?\\", "\\??\\"):
        cand = cand.removeprefix(nt_prefix)
    return cand


_SHORTNAME_STARTUP_VENDOR_RE = re.compile(
    r"^(?:(?:window|winnt)[a-z0-9_$-]*~\d+|progra[a-z0-9_$-]*~\d+\\(?:ssh|asus|msi|lenovo\\(?:legionspace|legion[a-z0-9_$-]*~\d+)))(?:\\|$)",
    re.IGNORECASE,
)


def _is_protected_command_vendor_path(raw_exe: str) -> bool:
    import ntpath as _ntpath

    norm_exe = _normalize_vendor_command_path(raw_exe)
    if not norm_exe or not re.match(r"^[A-Za-z]:\\", norm_exe):
        return False
    raw_segments = [seg for seg in norm_exe.split("\\") if seg]
    if len(raw_segments) < 2:
        return False
    cleaned_segments: list[str] = []
    for seg in raw_segments[1:]:
        if seg in (".", ".."):
            cleaned_segments.append(seg)
        else:
            trimmed = seg.rstrip(". ")
            if not trimmed:
                return True
            cleaned_segments.append(trimmed)
    collapsed = _ntpath.normpath(raw_segments[0] + "\\" + "\\".join(cleaned_segments))
    segments = [seg.rstrip(". ").lower() for seg in collapsed.split("\\") if seg]
    if ".." in segments:
        return True
    if len(segments) < 2:
        return False
    rel_after_drive = "\\".join(segments[1:])
    if any(
        rel_after_drive == sub or rel_after_drive.startswith(f"{sub}\\")
        for sub in _PROTECTED_STARTUP_VENDOR_SUBPATHS
    ):
        return True
    return bool(_SHORTNAME_STARTUP_VENDOR_RE.match(rel_after_drive))


def is_protected_startup_entry(name: str, command: str = "") -> bool:
    """Return True if a startup entry belongs to OEM controls, Windows Security, or connectivity."""
    norm_name = (name or "").strip().lower()
    compact_name = re.sub(r"[\s_-]+", "", norm_name)
    raw_exe = _extract_command_executable_path(command)
    cmd_stem = _extract_command_executable_stem(command)
    compact_stem = re.sub(r"[\s_-]+", "", cmd_stem)
    for prefix in PROTECTED_STARTUP_PREFIXES:
        compact_prefix = re.sub(r"[\s_-]+", "", prefix.lower())
        if norm_name.startswith(prefix) or (
            compact_prefix and compact_name.startswith(compact_prefix)
        ):
            return True
        if cmd_stem and (
            cmd_stem.startswith(prefix)
            or (compact_prefix and compact_stem.startswith(compact_prefix))
        ):
            return True
    return _is_protected_command_vendor_path(raw_exe)


def encode_startup_approved_bytes(
    enabled: bool,
    *,
    timestamp: datetime | None = None,
) -> bytes:
    """Encode a 12-byte ``StartupApproved\\Run`` ``REG_BINARY`` payload matching Task Manager."""
    if enabled:
        return b"\x02" + (b"\x00" * (_STARTUP_APPROVED_RECORD_BYTES - 1))

    dt_utc = (timestamp or datetime.now().astimezone()).astimezone(timezone.utc)
    ticks = round(dt_utc.timestamp() * _FILETIME_TICKS_PER_SECOND) + _FILETIME_UNIX_EPOCH_TICKS
    ticks = max(0, ticks)
    return b"\x03\x00\x00\x00" + struct.pack("<Q", ticks)


def decode_startup_approved_bytes(raw_value: bytes | bytearray | str | None) -> dict[str, Any]:
    """Decode a ``StartupApproved\\Run`` binary record into enabled state and local disable time."""
    if raw_value is None:
        data = b""
    elif isinstance(raw_value, str):
        cleaned_hex = raw_value.strip()
        data = bytes.fromhex(cleaned_hex) if cleaned_hex else b""
    else:
        data = bytes(raw_value)

    if not data:
        return {
            "present": False,
            "enabled": True,
            "status_byte": None,
            "disabled_at": None,
            "hex": "",
        }

    status_byte = int(data[0])
    # Windows Explorer treats even status flags (0x02, 0x06, 0x00) as enabled and odd flags (0x03, 0x01) as disabled.
    is_enabled = (status_byte & 1) == 0
    disabled_at: str | None = None

    if not is_enabled and len(data) >= _STARTUP_APPROVED_RECORD_BYTES:
        (filetime_ticks,) = struct.unpack("<Q", data[4:12])
        if filetime_ticks > _FILETIME_UNIX_EPOCH_TICKS:
            unix_sec = (filetime_ticks - _FILETIME_UNIX_EPOCH_TICKS) / float(
                _FILETIME_TICKS_PER_SECOND
            )
            try:
                disabled_at = epoch_to_local_iso(unix_sec)
            except (OSError, OverflowError, ValueError):
                disabled_at = None

    return {
        "present": True,
        "enabled": is_enabled,
        "status_byte": status_byte,
        "disabled_at": disabled_at,
        "hex": data.hex(),
    }


# Browsers register themselves under a generated code, which tells nobody what it is.
_PROGRAM_NAMES = {"chrome": "Google Chrome", "msedge": "Microsoft Edge", "brave": "Brave", "opera": "Opera"}


def classify_startup_entry(name: str, command: str = "") -> dict[str, Any]:
    """Return protection flag, display title, description, and trim recommendation for a Run entry."""
    raw_name = (name or "").strip()
    norm_name = raw_name.lower()
    cmd_stem = _extract_command_executable_stem(command)

    if is_protected_startup_entry(raw_name, command):
        return {
            "display_name": raw_name,
            "protected": True,
            "recommended_trim": False,
            "description": "Protected handheld hardware, security, or connectivity component.",
            "note": (
                "Kept enabled so handheld controls, security protection, and remote access stay intact."
            ),
        }

    for match_kind, pattern, meta in _KNOWN_STARTUP_RULES:
        matched = (
            (norm_name == pattern or cmd_stem == pattern)
            if match_kind == "exact"
            else (norm_name.startswith(pattern) or (bool(cmd_stem) and cmd_stem.startswith(pattern)))
        )
        if matched:
            return {
                "display_name": str(meta["display_name"]),
                "protected": False,
                "recommended_trim": bool(meta["recommended_trim"]),
                "description": str(meta["description"]),
                "note": str(meta["note"]),
            }

    generated = re.search(r"[0-9A-Fa-f]{16}", raw_name) and cmd_stem
    return {
        "display_name": _PROGRAM_NAMES.get(cmd_stem, cmd_stem.capitalize()) if generated else raw_name,
        "protected": False,
        "recommended_trim": False,
        "description": "Starts when you sign in to Windows.",
        "note": "",
    }


def _validate_startup_value_name(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned:
        raise SafetyViolationError("Startup item name cannot be empty.")
    if any(ord(ch) < 32 for ch in cleaned):
        raise SafetyViolationError(f"Startup item name contains control characters: {name!r}")
    return cleaned


def _local_backup_mirror_path(backup_dir: Path, device_id: str) -> Path | None:
    """Return this host's mirror path for one handheld, or ``None`` when its identity is unknown."""
    if not re.fullmatch(r"[0-9a-f]{32}", device_id or ""):
        return None
    stem = LOCAL_BACKUP_FILENAME.removesuffix(".json")
    return Path(backup_dir) / f"{stem}.{device_id}.json"


def _write_local_backup_mirror(mirror_path: Path, backup_payload: dict[str, Any]) -> None:
    mirror_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = mirror_path.with_name(f".{mirror_path.name}.{os.getpid()}.tmp")
    try:
        with tmp_path.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps(backup_payload, indent=2))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, mirror_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def list_user_startup_apps(
    transport: HandheldTransport,
    *,
    timeout: int = 20,
) -> dict[str, Any]:
    """List per-user ``HKCU`` sign-in startup apps, enabled state, and trim recommendations."""
    res = transport.run_python(_LIST_USER_STARTUP_REMOTE_PY, timeout=timeout)
    collected_at = local_iso_now()

    raw: dict[str, Any] = {}
    if res.ok and res.stdout.strip():
        try:
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                raw = parsed
        except json.JSONDecodeError:
            raw = {}

    if not res.ok or not raw.get("ok"):
        err_msg = str(
            raw.get("error") or res.stderr or "Could not query user startup applications."
        ).strip()
        return {
            "ok": False,
            "collected_at": collected_at,
            "error": err_msg,
            "apps": [],
            "has_backup": False,
            "backup_path": "",
            "counts": {
                "total": 0,
                "enabled": 0,
                "disabled": 0,
                "recommended_trim_enabled": 0,
                "protected": 0,
            },
        }

    approved_raw = (
        raw.get("approved_values") if isinstance(raw.get("approved_values"), dict) else {}
    )
    approved_ci: dict[str, dict[str, Any]] = {
        str(k).lower(): v for k, v in approved_raw.items() if isinstance(v, dict)
    }

    apps: list[dict[str, Any]] = []
    for item in raw.get("run_items") or []:
        if not isinstance(item, dict):
            continue
        val_name = str(item.get("name") or "").strip()
        if not val_name:
            continue
        cmd = str(item.get("command") or "")
        app_meta = approved_ci.get(val_name.lower())
        hex_str = str(app_meta.get("hex") or "") if isinstance(app_meta, dict) else ""
        decoded = decode_startup_approved_bytes(hex_str if hex_str else None)
        classified = classify_startup_entry(val_name, cmd)

        apps.append(
            {
                "name": val_name,
                "display_name": classified["display_name"],
                "command": cmd,
                "enabled": decoded["enabled"],
                "protected": classified["protected"],
                "recommended_trim": classified["recommended_trim"],
                "description": classified["description"],
                "note": classified["note"],
                "approved_present": decoded["present"],
                "approved_hex": decoded["hex"],
                "disabled_at": decoded["disabled_at"],
            }
        )

    apps.sort(
        key=lambda entry: (
            bool(entry["protected"]),
            not bool(entry["recommended_trim"]),
            entry["display_name"].lower(),
        )
    )

    counts = {
        "total": len(apps),
        "enabled": sum(1 for a in apps if a["enabled"]),
        "disabled": sum(1 for a in apps if not a["enabled"]),
        "recommended_trim_enabled": sum(
            1 for a in apps if a["enabled"] and a["recommended_trim"] and not a["protected"]
        ),
        "protected": sum(1 for a in apps if a["protected"]),
    }

    return {
        "ok": True,
        "collected_at": collected_at,
        "apps": apps,
        "has_backup": bool(raw.get("has_backup", False)),
        "backup_path": str(raw.get("backup_path") or ""),
        "counts": counts,
    }


def set_user_startup_app_enabled(
    transport: HandheldTransport,
    *,
    name: str,
    enabled: bool,
    backup_dir: Path | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    """Enable or disable a non-protected ``HKCU`` sign-in startup entry via ``StartupApproved\\Run``.

    Before each write, records the entry's original bytes on the handheld. ``backup_dir`` also
    receives a copy named after the handheld's identity, so it is never used for another device.
    """
    cleaned_name = _validate_startup_value_name(name)
    if is_protected_startup_entry(cleaned_name):
        raise SafetyViolationError(f"{cleaned_name} belongs to hardware, security or the connection, so it can't be changed here.")

    now_local = datetime.now().astimezone()
    encoded_bytes = encode_startup_approved_bytes(bool(enabled), timestamp=now_local)
    req_payload = {
        "name": cleaned_name,
        "enabled": bool(enabled),
        "new_hex": encoded_bytes.hex(),
        "created_at": now_local.isoformat(timespec="seconds"),
        "protected_prefixes": list(PROTECTED_STARTUP_PREFIXES),
    }
    remote_script = (
        "import json\n"
        f"REQ = json.loads({json.dumps(req_payload)!r})\n"
        + _SET_STARTUP_REMOTE_BODY
    )

    res = transport.run_python(remote_script, timeout=timeout)
    raw: dict[str, Any] = {}
    if res.stdout.strip():
        try:
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                raw = parsed
        except json.JSONDecodeError:
            raw = {}

    err_code = str(raw.get("error_code") or "")
    if err_code in ("protected", "not_found"):
        raise SafetyViolationError(str(raw.get("error") or f"Blocked startup change for {name!r}."))

    if not res.ok or not raw.get("ok"):
        err_msg = str(
            raw.get("error")
            or lost_connection(res, "The change may already be made. Refresh the list to see.")
            or res.stderr
            or f"Could not update startup setting for {cleaned_name!r}."
        ).strip()
        return {
            "ok": False,
            "name": cleaned_name,
            "enabled": bool(enabled),
            "error": err_msg,
        }

    local_mirror_str = ""
    baseline_data = raw.get("baseline")
    if backup_dir is not None and isinstance(baseline_data, dict):
        mirror_path = _local_backup_mirror_path(Path(backup_dir), str(raw.get("device_id") or ""))
        if mirror_path is not None:
            _write_local_backup_mirror(mirror_path, baseline_data)
            local_mirror_str = str(mirror_path)

    return {
        "ok": True,
        "name": str(raw.get("name") or cleaned_name),
        "enabled": bool(raw.get("enabled", enabled)),
        "approved_hex": str(raw.get("approved_hex") or encoded_bytes.hex()),
        "backup_created": bool(raw.get("backup_created", False)),
        "backup_path": str(raw.get("backup_path") or ""),
        "local_backup_path": local_mirror_str,
        "updated_at": now_local.isoformat(timespec="seconds"),
    }


def restore_user_startup_defaults(
    transport: HandheldTransport,
    *,
    backup_dir: Path | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    """Revert the startup entries this app changed, where they still hold the app's value.

    Entries changed since then (for example in Task Manager) are reported in ``skipped_values``.
    The backup is retired after a successful restore.
    """

    def _run_restore(fallback: dict[str, Any] | None) -> tuple[Any, dict[str, Any]]:
        req_payload = {
            "fallback_baseline": fallback,
            "protected_prefixes": list(PROTECTED_STARTUP_PREFIXES),
        }
        remote_script = (
            "import json\n"
            f"REQ = json.loads({json.dumps(req_payload)!r})\n"
            + _RESTORE_STARTUP_REMOTE_BODY
        )
        result = transport.run_python(remote_script, timeout=timeout)
        try:
            parsed = json.loads(result.stdout or "")
        except json.JSONDecodeError:
            parsed = None
        return result, parsed if isinstance(parsed, dict) else {}

    res, raw = _run_restore(None)
    mirror_path = (
        _local_backup_mirror_path(Path(backup_dir), str(raw.get("device_id") or ""))
        if backup_dir is not None
        else None
    )
    if raw.get("error_code") == "no_backup" and mirror_path is not None and mirror_path.is_file():
        try:
            fallback_baseline = json.loads(mirror_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise SafetyViolationError(
                f"Local startup baseline backup could not be parsed: {exc}"
            ) from exc
        res, raw = _run_restore(fallback_baseline)
    restored_at = local_iso_now()

    if not res.ok or not raw.get("ok"):
        err_msg = str(
            raw.get("error")
            or lost_connection(res, "Some entries may already be back. Refresh the list, then try again.")
            or res.stderr
            or "Could not restore user startup defaults."
        ).strip()
        return {
            "ok": False,
            "error_code": str(raw.get("error_code") or "restore_failed"),
            "error": err_msg,
            "restored_at": restored_at,
            "restored_values": [],
            "deleted_values": [],
            "skipped_values": [],
        }

    if mirror_path is not None and mirror_path.is_file():
        os.replace(mirror_path, mirror_path.with_name(f"{mirror_path.name}.restored"))

    return {
        "ok": True,
        "backup_source": str(raw.get("backup_source") or ""),
        "backup_path": str(raw.get("backup_path") or ""),
        "restored_values": list(raw.get("restored_values") or []),
        "deleted_values": list(raw.get("deleted_values") or []),
        "skipped_values": list(raw.get("skipped_values") or []),
        "restored_count": int(raw.get("restored_count") or 0),
        "deleted_count": int(raw.get("deleted_count") or 0),
        "restored_at": restored_at,
    }
