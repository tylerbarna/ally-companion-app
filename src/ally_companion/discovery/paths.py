"""Dynamic Windows Steam, Xbox, Epic, GOG, emulation, and volume discovery."""

from __future__ import annotations

import contextlib
import json
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import asdict, dataclass, field
from pathlib import PureWindowsPath

from ..safety import (
    REMOTE_WIN_LONG_PATH_PREAMBLE,
    SafetyViolationError,
    assert_safe_windows_target,
)
from ..transport.base import HandheldTransport


@dataclass(frozen=True)
class DiscoveredEnvironment:
    username: str
    steam_path: str
    steam_libraries: list[str]
    xbox_roots: list[str]
    emulation_roots: list[str]
    volumes: list[dict]
    backup_root: str
    epic_roots: list[str] = field(default_factory=list)
    gog_roots: list[str] = field(default_factory=list)
    user_profile: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _steam_lib_dedup_key(raw_path: str) -> str:
    cleaned = (raw_path or "").strip()
    if ":" in cleaned or "\\" in cleaned:
        norm = str(PureWindowsPath(cleaned.replace("/", "\\"))).rstrip("\\")
        return norm.lower()
    return cleaned.rstrip("/")


def parse_libraryfolders_vdf(vdf_text: str) -> list[str]:
    """Extract normalized, case-insensitively deduplicated Steam library paths from libraryfolders.vdf."""
    paths: list[str] = []
    seen_keys: dict[str, int] = {}
    for match in re.finditer(r'"path"\s+"([^"]+)"', vdf_text):
        candidate = match.group(1).replace("\\\\", "\\").strip()
        if not candidate:
            continue
        key = _steam_lib_dedup_key(candidate)
        if key not in seen_keys:
            seen_keys[key] = len(paths)
            paths.append(candidate)
        else:
            idx = seen_keys[key]
            if paths[idx] == paths[idx].lower() and candidate != candidate.lower():
                paths[idx] = candidate
    return paths


def _normalize_emulation_candidate(raw_path: str) -> str:
    cleaned = (raw_path or "").strip().strip("\"'").replace("/", "\\")
    if not cleaned or "%" in cleaned or "$" in cleaned:
        return ""
    win_p = PureWindowsPath(cleaned)
    norm = str(win_p).rstrip("\\")
    if len(norm) <= 3 and norm.endswith(":"):
        return ""
    if win_p.name.lower() == "roms":
        parent = str(win_p.parent).rstrip("\\")
        if len(parent) > 3 and not parent.endswith(":"):
            return parent
    return norm


def parse_emudeck_settings_ps1(ps1_text: str) -> list[str]:
    """Extract custom emulation root paths from EmuDeck settings.ps1 (handling UTF-8 BOM safely)."""
    found: list[str] = []
    cleaned_text = (ps1_text or "").lstrip("\ufeff")
    for raw_line in cleaned_text.splitlines():
        line = raw_line.strip().lstrip("\ufeff")
        if not line or line.startswith("#"):
            continue
        match = re.match(r"^\$(?:emulationPath|romsPath)\s*=\s*['\"]([^'\"]+)['\"]", line, flags=re.IGNORECASE)
        if match:
            cand = _normalize_emulation_candidate(match.group(1))
            if cand and cand not in found:
                found.append(cand)
    return found


def parse_es_de_settings_xml(xml_text: str) -> list[str]:
    """Extract custom ROMDirectory emulation root paths from ES-DE es_settings.xml (including rootless files)."""
    found: list[str] = []
    cleaned = (xml_text or "").lstrip("\ufeff \t\r\n")
    if not cleaned:
        return found
    body_no_decl = re.sub(r"^(?:<\?xml[^>]*\?>\s*)+", "", cleaned, flags=re.IGNORECASE)
    wrapped = f"<root>\n{body_no_decl}\n</root>"
    try:
        root = ET.fromstring(wrapped)
        for elem in root.findall(".//string"):
            if (elem.attrib.get("name") or "").strip() == "ROMDirectory":
                cand = _normalize_emulation_candidate(elem.attrib.get("value", ""))
                if cand and cand not in found:
                    found.append(cand)
    except ET.ParseError:
        for match in re.finditer(
            r'<string\s+[^>]*name=["\']ROMDirectory["\'][^>]*value=["\']([^"\']+)["\']',
            cleaned,
            flags=re.IGNORECASE,
        ):
            cand = _normalize_emulation_candidate(match.group(1))
            if cand and cand not in found:
                found.append(cand)
    return found


def choose_backup_root(
    volumes: list[dict],
    *,
    user_profile: str = "",
    preferred_data_root: str = "",
    preferred_min_total_gib: float = 32.0,
    min_free_gib: float = 5.0,
) -> str:
    """Select a safe default companion data root, preferring >=32 GiB SD/fixed drives over small USB sticks.

    Args:
        volumes: Discovered Windows drive dictionaries containing ``letter``, ``free_bytes``, and ``total_bytes``.
        user_profile: Remote Windows ``%USERPROFILE%`` fallback parent when no secondary volume qualifies.
        preferred_data_root: Explicit user-configured backup root path if set.
        preferred_min_total_gib: Minimum capacity in GiB preferred over small removable thumb drives.
        min_free_gib: Minimum free space in GiB required to auto-select any non-C secondary drive.
    """
    if preferred_data_root.strip():
        cleaned_pref = preferred_data_root.strip()
        try:
            return assert_safe_windows_target(cleaned_pref)
        except SafetyViolationError:
            pass

    preferred_bytes = int(max(0.0, float(preferred_min_total_gib)) * (1024**3))
    min_free_bytes = int(max(0.0, float(min_free_gib)) * (1024**3))

    non_c = [
        v
        for v in volumes
        if str(v.get("letter") or "").strip().upper() not in ("", "C")
        # Google Drive adds a drive letter that looks like a disk, but its top folder cannot be written to.
        and str(v.get("label") or "").strip().lower() != "google drive"
        and int(v.get("free_bytes") or 0) > min_free_bytes
    ]
    if non_c:
        preferred = [
            v
            for v in non_c
            if max(int(v.get("total_bytes") or 0), int(v.get("free_bytes") or 0)) >= preferred_bytes
            or int(v.get("drive_type") or 0) == 3
            or "sd" in str(v.get("label") or "").lower()
        ]
        chosen = preferred[0] if preferred else non_c[0]
        letter = str(chosen["letter"]).strip().upper()
        return f"{letter}:\\AllyCompanion"

    up = (user_profile or r"C:\Users\Public").rstrip("\\/")
    cand_fallback = f"{up}/AllyCompanion" if (up.startswith("/") and not up.startswith("//")) else f"{up}\\AllyCompanion"
    try:
        return assert_safe_windows_target(cand_fallback)
    except SafetyViolationError:
        return r"C:\Users\Public\AllyCompanion"


DISCOVER_ENVIRONMENT_REMOTE_SNIPPET = (
    "import ctypes, json, os, re, subprocess, xml.etree.ElementTree as ET\n"
    + REMOTE_WIN_LONG_PATH_PREAMBLE
    + "\nenable_remote_win_long_paths()\n"
    + r"""
from ctypes import wintypes
try:
    import winreg
except ImportError:
    winreg = None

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
        st = os.lstat(p)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _safe_listdir(p):
    try:
        return os.listdir(p)
    except OSError:
        return []

def probe_volumes_ctypes():
    if os.name != "nt" or not hasattr(ctypes, "windll"):
        return []
    k32 = ctypes.windll.kernel32
    prev_err = k32.SetErrorMode(1)
    try:
        mask = int(k32.GetLogicalDrives())
        out = []
        for idx in range(26):
            if not (mask & (1 << idx)):
                continue
            letter = chr(ord("A") + idx)
            root = f"{letter}:\\"
            dtype = int(k32.GetDriveTypeW(wintypes.LPCWSTR(root)))
            if dtype not in (2, 3):
                continue
            free_avail = ctypes.c_ulonglong(0)
            total_b = ctypes.c_ulonglong(0)
            total_free = ctypes.c_ulonglong(0)
            ok_space = k32.GetDiskFreeSpaceExW(
                wintypes.LPCWSTR(root),
                ctypes.byref(free_avail),
                ctypes.byref(total_b),
                ctypes.byref(total_free),
            )
            if not ok_space or total_b.value <= 0:
                continue
            vol_buf = ctypes.create_unicode_buffer(261)
            fs_buf = ctypes.create_unicode_buffer(261)
            serial = wintypes.DWORD(0)
            max_comp = wintypes.DWORD(0)
            flags = wintypes.DWORD(0)
            ok_info = k32.GetVolumeInformationW(
                wintypes.LPCWSTR(root),
                vol_buf,
                260,
                ctypes.byref(serial),
                ctypes.byref(max_comp),
                ctypes.byref(flags),
                fs_buf,
                260,
            )
            out.append({
                "letter": letter,
                "root": root,
                "fs": fs_buf.value if ok_info else "",
                "label": vol_buf.value if ok_info else "",
                "free_bytes": int(free_avail.value),
                "total_bytes": int(total_b.value),
                "drive_type": dtype,
            })
        return out
    except Exception:
        return []
    finally:
        k32.SetErrorMode(prev_err)

def probe_volumes_fallback():
    vols = probe_volumes_ctypes()
    if vols:
        return vols
    try:
        ps_vol = (
            "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
            "$ProgressPreference = 'SilentlyContinue'; "
            "Get-Volume | Where-Object { $_.DriveLetter } "
            "| Select-Object DriveLetter, FileSystem, FileSystemLabel, SizeRemaining, Size | ConvertTo-Json -Compress"
        )
        vol_raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_vol],
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        vols_obj = json.loads(vol_raw or "[]")
        if isinstance(vols_obj, dict):
            vols_obj = [vols_obj]
        for v in vols_obj:
            dl = str(v.get("DriveLetter") or "").strip()
            if dl:
                vols.append({
                    "letter": dl,
                    "root": f"{dl}:\\",
                    "fs": str(v.get("FileSystem") or ""),
                    "label": str(v.get("FileSystemLabel") or ""),
                    "free_bytes": int(v.get("SizeRemaining") or 0),
                    "total_bytes": int(v.get("Size") or 0),
                })
    except Exception:
        pass
    return vols

def get_steam_path():
    if winreg:
        candidates = []
        for hive, sub in [
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam"),
        ]:
            for val_name in ("InstallPath", "SteamPath"):
                try:
                    with winreg.OpenKey(hive, sub) as k:
                        val, _ = winreg.QueryValueEx(k, val_name)
                        if val and _safe_isdir(val):
                            candidates.append(os.path.normpath(str(val)))
                except OSError:
                    pass
        if candidates:
            for c in candidates:
                if c != c.lower():
                    return c
            return candidates[0]
    for c in [r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"]:
        if _safe_isdir(c):
            return c
    return ""

steam_path = get_steam_path()
libs = []
_seen_libs_norm = {}

def _add_steam_library(raw_lib):
    global steam_path
    if not raw_lib or not _safe_isdir(raw_lib):
        return
    norm_p = os.path.normpath(raw_lib)
    norm_k = os.path.normcase(norm_p)
    if norm_k not in _seen_libs_norm:
        _seen_libs_norm[norm_k] = len(libs)
        libs.append(norm_p)
    else:
        idx = _seen_libs_norm[norm_k]
        if libs[idx] == libs[idx].lower() and norm_p != norm_p.lower():
            libs[idx] = norm_p
            if steam_path and os.path.normcase(os.path.normpath(steam_path)) == norm_k:
                steam_path = norm_p

if steam_path:
    _add_steam_library(steam_path)
    vdf = os.path.join(steam_path, "steamapps", "libraryfolders.vdf")
    if _safe_isfile(vdf):
        try:
            with open(vdf, "r", encoding="utf-8", errors="replace") as vfh:
                txt = vfh.read()
        except OSError:
            txt = ""
        for m in re.finditer(r'"path"\s+"([^"]+)"', txt):
            p = os.path.normpath(m.group(1).replace("\\\\", "\\"))
            _add_steam_library(p)

vols = probe_volumes_fallback()

xbox_roots = []
epic_roots = []
gog_roots = []
for v in vols:
    cand = os.path.join(v["root"], "XboxGames")
    if _safe_isdir(cand) and cand not in xbox_roots:
        xbox_roots.append(cand)
    ec = os.path.join(v["root"], "Epic Games")
    if _safe_isdir(ec) and ec not in epic_roots:
        epic_roots.append(ec)
    gc = os.path.join(v["root"], "GOG Games")
    if _safe_isdir(gc) and gc not in gog_roots:
        gog_roots.append(gc)

for default_epic in [r"C:\Program Files\Epic Games", r"C:\Program Files (x86)\Epic Games"]:
    if _safe_isdir(default_epic) and default_epic not in epic_roots:
        epic_roots.append(default_epic)
epic_manifests = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), r"Epic\EpicGamesLauncher\Data\Manifests")
if _safe_isdir(epic_manifests):
    for fn in _safe_listdir(epic_manifests):
        if fn.lower().endswith(".item"):
            try:
                with open(os.path.join(epic_manifests, fn), "r", encoding="utf-8", errors="replace") as efh:
                    edata = json.loads(efh.read())
            except (OSError, ValueError):
                continue
            if not isinstance(edata, dict):
                continue
            iloc = os.path.normpath(str(edata.get("InstallLocation") or "").strip())
            if iloc and _safe_isdir(iloc):
                ep_parent = os.path.dirname(iloc)
                if len(ep_parent.rstrip("\\")) > 3 and ep_parent not in epic_roots:
                    epic_roots.append(ep_parent)

for default_gog in [r"C:\Program Files (x86)\GOG Galaxy\Games", r"C:\GOG Games"]:
    if _safe_isdir(default_gog) and default_gog not in gog_roots:
        gog_roots.append(default_gog)
if winreg:
    for gog_sub in (r"SOFTWARE\WOW6432Node\GOG.com\Games", r"SOFTWARE\GOG.com\Games"):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, gog_sub) as gk:
                idx = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(gk, idx)
                        idx += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(gk, sub_name) as gsub:
                            gpath_raw = ""
                            for vname in ("path", "PATH"):
                                try:
                                    v, _ = winreg.QueryValueEx(gsub, vname)
                                    gpath_raw = str(v or "").strip()
                                    if gpath_raw:
                                        break
                                except OSError:
                                    continue
                            gpath = os.path.normpath(gpath_raw) if gpath_raw else ""
                            if gpath and _safe_isdir(gpath):
                                gp = os.path.dirname(gpath)
                                if len(gp.rstrip("\\")) > 3 and gp not in gog_roots:
                                    gog_roots.append(gp)
                    except OSError:
                        continue
        except OSError:
            continue

emu_roots = []
def add_emu_dir(raw_p):
    if not raw_p:
        return
    try:
        expanded = os.path.normpath(os.path.expandvars(raw_p.strip().strip("\"'")))
    except OSError:
        return
    if len(expanded.rstrip("\\")) <= 3:
        return
    if os.path.basename(expanded).lower() == "roms":
        parent = os.path.dirname(expanded)
        if len(parent.rstrip("\\")) > 3 and _safe_isdir(parent) and not _safe_islink(parent):
            if parent not in emu_roots:
                emu_roots.append(parent)
            return
    if _safe_isdir(expanded) and not _safe_islink(expanded) and expanded not in emu_roots:
        emu_roots.append(expanded)

_custom_emu_override = str(globals().get("_ALLY_CUSTOM_EMU_ROOT") or "").strip()
if _custom_emu_override:
    add_emu_dir(_custom_emu_override)

user_profile = os.environ.get("USERPROFILE", "")
appdata = os.environ.get("APPDATA", "")

for ps1_cfg in [
    os.path.join(appdata, r"EmuDeck\settings.ps1") if appdata else "",
    os.path.join(user_profile, r"AppData\Roaming\EmuDeck\settings.ps1") if user_profile else "",
    os.path.join(user_profile, r"emudeck\settings.ps1") if user_profile else "",
]:
    if ps1_cfg and _safe_isfile(ps1_cfg):
        try:
            with open(ps1_cfg, "r", encoding="utf-8-sig", errors="replace") as pfh:
                for ln in pfh:
                    s = ln.strip().lstrip("\ufeff")
                    if not s or s.startswith("#"):
                        continue
                    m = re.match(r"^\$(?:emulationPath|romsPath)\s*=\s*['\"]([^'\"]+)['\"]", s, flags=re.I)
                    if m:
                        add_emu_dir(m.group(1))
        except OSError:
            pass

for xml_cfg in [
    os.path.join(user_profile, r"EmuDeck\EmulationStation-DE\ES-DE\settings\es_settings.xml") if user_profile else "",
    os.path.join(appdata, r"EmuDeck\EmulationStation-DE\settings\es_settings.xml") if appdata else "",
    os.path.join(appdata, r"EmuDeck\EmulationStation-DE\ES-DE\settings\es_settings.xml") if appdata else "",
    os.path.join(user_profile, r"ES-DE\settings\es_settings.xml") if user_profile else "",
]:
    if xml_cfg and _safe_isfile(xml_cfg):
        try:
            with open(xml_cfg, "r", encoding="utf-8-sig", errors="replace") as xfh:
                xtxt = xfh.read().lstrip("\ufeff \t\r\n")
            xbody = re.sub(r"^(?:<\?xml[^>]*\?>\s*)+", "", xtxt, flags=re.I)
            try:
                xroot = ET.fromstring("<root>\n" + xbody + "\n</root>")
                for elem in xroot.findall(".//string"):
                    if (elem.attrib.get("name") or "").strip() == "ROMDirectory":
                        add_emu_dir(elem.attrib.get("value", ""))
            except ET.ParseError:
                for m in re.finditer(r'<string\s+[^>]*name=["\']ROMDirectory["\'][^>]*value=["\']([^"\']+)["\']', xtxt, flags=re.I):
                    add_emu_dir(m.group(1))
        except OSError:
            pass

for v in vols:
    add_emu_dir(os.path.join(v["root"], "Emulation"))
if user_profile:
    for rel in ["Emulation", r"EmuDeck\Emulation", r"AppData\Roaming\EmuDeck"]:
        add_emu_dir(os.path.join(user_profile, rel))
"""
)


def discover_environment(
    transport: HandheldTransport,
    preferred_data_root: str = "",
    *,
    custom_emulation_root: str | None = None,
    timeout: int = 25,
    preferred_min_total_gib: float = 32.0,
    min_free_gib: float = 5.0,
) -> DiscoveredEnvironment:
    """Discover volumes, Steam/Xbox/Epic/GOG/emulation roots, and safe backup root on the handheld."""
    if custom_emulation_root is not None:
        raw_custom_emu = custom_emulation_root.strip()
    else:
        raw_custom_emu = str(getattr(transport, "_ally_custom_emulation_root", "") or "").strip()
        if not raw_custom_emu and os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip():
            with contextlib.suppress(Exception):
                from ..config import load_config

                raw_custom_emu = str(load_config().custom_emulation_root or "").strip()

    safe_custom_emu = ""
    if raw_custom_emu:
        with contextlib.suppress(SafetyViolationError):
            safe_custom_emu = assert_safe_windows_target(raw_custom_emu)

    preamble = f"_ALLY_CUSTOM_EMU_ROOT = {json.dumps(safe_custom_emu)}\n" if safe_custom_emu else ""
    py = (
        preamble
        + DISCOVER_ENVIRONMENT_REMOTE_SNIPPET
        + """
print(json.dumps({
    "username": os.environ.get("USERNAME", ""),
    "user_profile": user_profile,
    "steam_path": steam_path,
    "steam_libraries": libs,
    "xbox_roots": xbox_roots,
    "epic_roots": epic_roots,
    "gog_roots": gog_roots,
    "emulation_roots": emu_roots,
    "volumes": vols,
}))
"""
    )
    def _safe_error_fallback_root(raw_pref: str) -> str:
        cleaned_pref = (raw_pref or "").strip()
        if not cleaned_pref:
            return ""
        try:
            return assert_safe_windows_target(cleaned_pref)
        except SafetyViolationError:
            return ""

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return DiscoveredEnvironment("", "", [], [], [], [], _safe_error_fallback_root(preferred_data_root))
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return DiscoveredEnvironment("", "", [], [], [], [], _safe_error_fallback_root(preferred_data_root))

    vols = data.get("volumes", [])
    backup_root = choose_backup_root(
        vols,
        user_profile=str(data.get("user_profile") or ""),
        preferred_data_root=preferred_data_root,
        preferred_min_total_gib=preferred_min_total_gib,
        min_free_gib=min_free_gib,
    )
    return DiscoveredEnvironment(
        username=data.get("username", ""),
        steam_path=data.get("steam_path", ""),
        steam_libraries=data.get("steam_libraries", []),
        xbox_roots=data.get("xbox_roots", []),
        emulation_roots=data.get("emulation_roots", []),
        volumes=vols,
        backup_root=backup_root,
        epic_roots=data.get("epic_roots", []),
        gog_roots=data.get("gog_roots", []),
        user_profile=str(data.get("user_profile") or ""),
    )
