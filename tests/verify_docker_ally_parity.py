#!/usr/bin/env python3
"""Multi-Method Docker-vs-Real-ROG-Ally Schema Parity Verifier (v2.0.0).

Validates any `HandheldTransport` (all 4 Dockerized ROG Ally appliance profiles
`fresh_rc72la`, `brownfield_rc72la`, `dual_ntfs_rc72la`, `thermal_rc71l`, plus optional
`--include-live-ally`) against `golden_ally_schema.json` across 4 multi-method domains:
  1. Storage, Partitions & Filesystems (4 ways: ctypes, Direct Storage CIM, Storage CDXML,
     Win32 WMI, plus Windows 11 25H2 Python reparse/junction/case/drive-root semantics)
  2. Hardware, BIOS, Battery Health & Drivers (3 ways: Win32 WMI, root/wmi MI vs DCOM,
     and pure Python winreg class keys)
  3. Power, Sleep, Services, Firewall & Security (3+ ways: powercfg /list /getactivescheme
     /query /qh /a, sc.exe vs Get-Service vs Win32_Service, netsh vs Get-NetFirewallRule
     vs MSFT_NetFirewallRule, Defender CIM vs winreg)
  4. Processes, Session Isolation & Anticipated Companion Surfaces (tasklist CSV vs
     Get-Process vs Win32_Process, where.exe/winget/py/ludusavi/robocopy, ASUS & Xbox
     services, ACSE UWP LocalState skeleton, GameBar/GameConfigStore, Moonlight QSettings,
     Explorer\\StartupApproved\\Run REG_BINARY, and Steam localconfig/remotecache VDFs)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent


def _ensure_ally_companion_importable() -> None:
    candidates = [
        HERE.parent / "src",
        HERE.parents[1] / "src" if len(HERE.parents) >= 2 else None,
        Path(os.environ.get("ALLY_COMPANION_SRC", "")) if os.environ.get("ALLY_COMPANION_SRC") else None,
        Path.cwd() / "src",
        Path.cwd().parent / "ally-companion" / "src",
        Path.home() / "Documents" / "GitHub" / "ally-companion" / "src",
    ]
    for cand in candidates:
        if cand and (cand / "ally_companion" / "__init__.py").is_file():
            cand_str = str(cand)
            if cand_str not in sys.path:
                sys.path.insert(0, cand_str)
            return


_ensure_ally_companion_importable()

from ally_companion.features.rescue import _LIST_USER_PROCESSES_PS
from ally_companion.transport.base import HandheldTransport
from ally_companion.transport.ssh import SshTransport, clear_resolved_python_cache

DEFAULT_DOCKER_IMAGE = "ally-companion-sim:test"
DOCKER_PROFILES = ("fresh_rc72la", "brownfield_rc72la", "dual_ntfs_rc72la", "thermal_rc71l")

REMOTE_PY_PARITY_PROBE = r"""
import ctypes
from ctypes import wintypes
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

try:
    import winreg
except ImportError:
    winreg = None


def classify_scalar(val: str) -> str:
    if val == "":
        return "empty_str"
    if re.fullmatch(r"\d{17}", val):
        return "steamid64_17digits"
    if re.fullmatch(r"[0-9a-fA-F]{40}", val):
        return "sha1_40hex"
    if re.fullmatch(r"[01]", val):
        return "bool_digit_str"
    if re.fullmatch(r"-?\d+", val):
        return "numeric_str"
    if re.fullmatch(r"0x[0-9a-fA-F]+", val):
        return "hex_str"
    if ":\\\\" in val or ":/" in val or ":\\" in val:
        return "windows_path_str"
    return "nonempty_str"


def anonymize_path_template(p: str) -> str:
    if not p:
        return ""
    out = p
    for env_key in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "ProgramData", "ProgramFiles(x86)", "ProgramFiles", "SystemRoot"):
        ev = os.environ.get(env_key, "")
        if ev and out.lower().startswith(ev.lower()):
            out = f"%{env_key}%" + out[len(ev):]
            break
    uname = os.environ.get("USERNAME", "")
    if uname:
        out = re.sub(re.escape(uname), "<USER>", out, flags=re.IGNORECASE)
    return out


def probe_ctypes():
    if not hasattr(ctypes, "windll"):
        return {"available": False}
    k32 = ctypes.windll.kernel32
    prev = k32.SetErrorMode(1)
    try:
        mask = k32.GetLogicalDrives()
        letters = [chr(ord("A") + i) for i in range(26) if (int(mask) & (1 << i))]
        drives = {}
        for letter in [*letters, "Z"]:
            root = f"{letter}:\\"
            dtype = k32.GetDriveTypeW(wintypes.LPCWSTR(root))
            free_avail = ctypes.c_ulonglong(0)
            total_b = ctypes.c_ulonglong(0)
            total_free = ctypes.c_ulonglong(0)
            ok_space = k32.GetDiskFreeSpaceExW(
                wintypes.LPCWSTR(root),
                ctypes.byref(free_avail),
                ctypes.byref(total_b),
                ctypes.byref(total_free),
            )
            d_ent = {
                "drive_type_int": int(dtype),
                "drive_type_py_type": type(dtype).__name__,
                "space_ok_return": int(ok_space),
                "space_tuple_py_types": [
                    type(free_avail.value).__name__,
                    type(total_b.value).__name__,
                    type(total_free.value).__name__,
                ],
                "total_bytes_gt_zero": bool(total_b.value > 0),
                "free_avail_le_total": bool(0 <= free_avail.value <= total_b.value),
            }
            if letter in letters and int(ok_space):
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
                d_ent["volume_info"] = {
                    "ok_return_int": int(ok_info),
                    "fs_name": fs_buf.value,
                    "label_py_type": type(vol_buf.value).__name__,
                    "serial_nonzero": bool(serial.value != 0),
                    "max_component_length": int(max_comp.value),
                    "fs_flags_int": int(flags.value),
                    "fs_flags_hex": f"0x{int(flags.value):08X}",
                }
            drives[letter] = d_ent
        return {
            "available": True,
            "logical_drives_mask_py_type": type(mask).__name__,
            "logical_drives_letters": letters,
            "drives": drives,
            "shell32_is_user_an_admin_int": int(ctypes.windll.shell32.IsUserAnAdmin()),
        }
    finally:
        k32.SetErrorMode(prev)


def probe_fs_semantics(mounted_letters):
    st_c = os.stat("C:\\")
    has_file_attrs = hasattr(st_c, "st_file_attributes")
    has_reparse_tag = hasattr(st_c, "st_reparse_tag")

    case_checks = {
        "lowercase_system_exe_exists": os.path.exists(r"c:\windows\system32\openssh\sshd.exe"),
        "normcase_upper_forward_slash": os.path.normcase("C:/Windows/System32"),
        "samefile_mixed_case_and_slashes": os.path.samefile(r"C:\Windows\System32", "c:/windows/system32"),
    }

    d_checks = {"has_d": ("D" in mounted_letters)}
    if "D" in mounted_letters:
        d_checks["abspath_D_colon"] = os.path.abspath("D:")
        d_checks["abspath_D_backslash"] = os.path.abspath("D:\\")
        d_checks["isdir_D_colon"] = os.path.isdir("D:")
        d_checks["isdir_D_backslash"] = os.path.isdir("D:\\")
        try:
            os.stat("D:")
            d_checks["stat_D_colon_ok"] = True
        except OSError:
            d_checks["stat_D_colon_ok"] = False

    def inspect_junction(p: str):
        if not os.path.lexists(p):
            return {"lexists": False}
        lst = os.lstat(p)
        fattr = int(getattr(lst, "st_file_attributes", 0))
        rtag = int(getattr(lst, "st_reparse_tag", 0))
        out = {
            "lexists": True,
            "has_reparse_bit_0x400": bool(fattr & 0x400),
            "has_dir_bit_0x10": bool(fattr & 0x10),
            "reparse_tag": rtag,
            "is_mount_point_0xA0000003": (rtag == 0xA0000003),
            "os_path_islink": os.path.islink(p),
        }
        try:
            rl = os.readlink(p)
            out["readlink_ok"] = True
            out["readlink_extended_prefix"] = rl.startswith("\\\\?\\")
        except OSError:
            out["readlink_ok"] = False
        try:
            os.stat(p)
            os.listdir(p)
            out["follow_ok"] = True
        except OSError as exc:
            out["follow_ok"] = False
            out["follow_errno"] = getattr(exc, "errno", None)
            out["follow_winerror"] = getattr(exc, "winerror", None)
        return out

    c_junc = inspect_junction(r"C:\Users\Default User")
    rad = os.environ.get("APPDATA", "")
    c_to_d_junc = {"found": False}
    emu_dir = os.path.join(rad, "EmuDeck", "Emulators") if rad else ""
    if emu_dir and os.path.isdir(emu_dir):
        for d1 in sorted(os.listdir(emu_dir)):
            p1 = os.path.join(emu_dir, d1)
            cands = [p1]
            try:
                if os.path.isdir(p1) and not (int(getattr(os.lstat(p1), "st_file_attributes", 0)) & 0x400):
                    cands.extend(os.path.join(p1, d2) for d2 in sorted(os.listdir(p1))[:15])
            except OSError:
                pass
            for cand in cands:
                try:
                    lst = os.lstat(cand)
                    if int(getattr(lst, "st_file_attributes", 0)) & 0x400:
                        rl = os.readlink(cand)
                        tdrv = (rl[4:6] if rl.startswith("\\\\?\\") and len(rl) >= 6 else rl[:2]).upper()
                        if tdrv == "D:":
                            c_to_d_junc = {"found": True, **inspect_junction(cand)}
                            break
                except OSError:
                    continue
            if c_to_d_junc.get("found"):
                break

    return {
        "has_st_file_attributes": has_file_attrs,
        "has_st_reparse_tag": has_reparse_tag,
        "case_insensitivity": case_checks,
        "drive_d_semantics": d_checks,
        "c_to_c_junction": c_junc,
        "c_to_d_exfat_junction": c_to_d_junc,
    }


def query_reg(hive, subkey, name):
    if winreg is None:
        return {"exists": False, "error_class": "ImportError"}
    try:
        with winreg.OpenKey(hive, subkey) as k:
            val, rtype = winreg.QueryValueEx(k, name)
            ent = {"exists": True, "regtype": int(rtype), "py_type": type(val).__name__}
            if isinstance(val, (bytes, bytearray)):
                ent["byte_len"] = len(val)
            else:
                ent["val"] = val
            return ent
    except OSError as exc:
        return {
            "exists": False,
            "error_class": type(exc).__name__,
            "errno": getattr(exc, "errno", None),
            "winerror": getattr(exc, "winerror", None),
        }


def enum_reg_types(hive, subkey):
    if winreg is None:
        return {"exists": False}
    try:
        with winreg.OpenKey(hive, subkey) as k:
            _, nval, _ = winreg.QueryInfoKey(k)
            vals = {}
            for i in range(nval):
                vn, vv, vt = winreg.EnumValue(k, i)
                if vn.lower() in {"certificate", "key", "uniqueid", "hosts"}:
                    continue
                ent = {"regtype": int(vt), "py_type": type(vv).__name__}
                if isinstance(vv, (bytes, bytearray)):
                    ent["byte_len"] = len(vv)
                vals[vn] = ent
            return {"exists": True, "count": nval, "values": vals}
    except OSError as exc:
        return {"exists": False, "error_class": type(exc).__name__, "errno": getattr(exc, "errno", None), "winerror": getattr(exc, "winerror", None)}


def probe_winreg():
    if winreg is None:
        return {"available": False}, ""
    hkcu_sp = query_reg(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath")
    hkcu_se = query_reg(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamExe")
    hklm_ip = query_reg(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath")
    hklm_sp = query_reg(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "SteamPath")

    def fmt_steam(info):
        if not info.get("exists"):
            return info
        s = str(info["val"])
        return {
            "exists": True,
            "regtype": info["regtype"],
            "py_type": info["py_type"],
            "uses_forward_slash": ("/" in s and "\\" not in s),
            "uses_backslash": ("\\" in s and "/" not in s),
            "drive_letter_case": ("lower" if s[:1].islower() else "upper") if s[:1].isalpha() else "other",
            "path_exists_on_disk": os.path.exists(s),
        }

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\GOG.com\Games") as gk:
            nsub, nval, _ = winreg.QueryInfoKey(gk)
            gog = {"exists": True, "subkey_count": int(nsub), "value_count": int(nval)}
    except OSError as exc:
        gog = {
            "exists": False,
            "error_class": type(exc).__name__,
            "errno": getattr(exc, "errno", None),
            "winerror": getattr(exc, "winerror", None),
        }

    bios = {
        vn: query_reg(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS", vn)
        for vn in ("SystemManufacturer", "SystemProductName", "SystemFamily", "BIOSVersion", "BIOSReleaseDate")
    }
    cv = {
        vn: query_reg(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", vn)
        for vn in ("ProductName", "DisplayVersion", "CurrentBuildNumber", "UBR")
    }
    gpu_cls = enum_reg_types(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}\0000")

    wifi_cls = {"exists": False}
    nic_base = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e972-e325-11ce-bfc1-08002be10318}"
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, nic_base) as nk:
            nsub, _, _ = winreg.QueryInfoKey(nk)
            for i in range(nsub):
                sk = winreg.EnumKey(nk, i)
                if sk.isdigit():
                    cand_s = enum_reg_types(winreg.HKEY_LOCAL_MACHINE, nic_base + "\\" + sk)
                    dd = query_reg(winreg.HKEY_LOCAL_MACHINE, nic_base + "\\" + sk, "DriverDesc")
                    if dd.get("exists") and any(t in str(dd.get("val", "")).lower() for t in ("wi-fi", "mt7922", "rz616", "wireless")):
                        wifi_cls = cand_s
                        break
    except OSError:
        pass

    sa_bin = enum_reg_types(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run")
    gamebar = enum_reg_types(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\GameBar")
    gamecfg = enum_reg_types(winreg.HKEY_CURRENT_USER, r"System\GameConfigStore")
    gamingsvc = enum_reg_types(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\GamingServices")
    moonlight = enum_reg_types(winreg.HKEY_CURRENT_USER, r"Software\Moonlight Game Streaming Project\Moonlight")
    def_rtp = enum_reg_types(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows Defender\Real-Time Protection")

    steam_dir = ""
    if hkcu_sp.get("exists") and os.path.isdir(str(hkcu_sp["val"])):
        steam_dir = os.path.normpath(str(hkcu_sp["val"]))
    elif hklm_ip.get("exists") and os.path.isdir(str(hklm_ip["val"])):
        steam_dir = os.path.normpath(str(hklm_ip["val"]))

    return (
        {
            "available": True,
            "hkcu_valve_steam_steampath": fmt_steam(hkcu_sp),
            "hkcu_valve_steam_steamexe": fmt_steam(hkcu_se),
            "hklm_wow6432_valve_steam_installpath": fmt_steam(hklm_ip),
            "hklm_wow6432_valve_steam_steampath": fmt_steam(hklm_sp),
            "hklm_wow6432_gog_games": gog,
            "hklm_hardware_bios": bios,
            "hklm_windows_nt_currentversion": cv,
            "gpu_class_0000": gpu_cls,
            "wifi_class_mt7922": wifi_cls,
            "startup_approved_run": sa_bin,
            "hkcu_gamebar": gamebar,
            "hkcu_gameconfigstore": gamecfg,
            "hklm_gamingservices": gamingsvc,
            "hkcu_moonlight": moonlight,
            "hklm_defender_rtp": def_rtp,
        },
        steam_dir,
    )


def parse_vdf_tree(text: str):
    tokens = re.findall(r'"([^"\\]*(?:\\.[^"\\]*)*)"|(\{)|(\})', text)
    stack = [{}]
    pending = None
    for s_tok, lb, rb in tokens:
        if lb:
            nd = {}
            stack[-1][pending if pending is not None else "_anon"] = nd
            stack.append(nd)
            pending = None
        elif rb:
            if len(stack) > 1:
                stack.pop()
            pending = None
        else:
            if pending is None:
                pending = s_tok
            else:
                stack[-1][pending] = s_tok
                pending = None
    return stack[0]


def probe_steam_files(steam_dir: str):
    out = {
        "libraryfolders_vdf": {"present": False},
        "sample_appmanifest_acf": {"present": False},
        "localconfig_vdf": {"present": False},
        "remotecache_vdf": {"present": False},
    }
    if not steam_dir:
        return out
    sa = os.path.join(steam_dir, "steamapps")
    vdf_p = os.path.join(sa, "libraryfolders.vdf")
    if os.path.isfile(vdf_p):
        with open(vdf_p, "r", encoding="utf-8", errors="replace") as fh:
            raw = fh.read()
        tree = parse_vdf_tree(raw)
        rk = next(iter(tree.keys()), "")
        lf = tree.get(rk, {}) if isinstance(tree.get(rk), dict) else {}
        idx_keys = list(lf.keys())
        s_keys, sub_keys = [], []
        double_bs = False
        apps_digits = True
        for k in idx_keys:
            ent = lf.get(k)
            if not isinstance(ent, dict):
                continue
            for ek, ev in ent.items():
                if isinstance(ev, dict):
                    if ek not in sub_keys:
                        sub_keys.append(ek)
                    if ek == "apps":
                        for ak, av in ev.items():
                            if not (ak.isdigit() and str(av).isdigit()):
                                apps_digits = False
                else:
                    if ek not in s_keys:
                        s_keys.append(ek)
                    if ek == "path" and "\\\\" in str(ev):
                        double_bs = True
        out["libraryfolders_vdf"] = {
            "present": True,
            "root_key": rk,
            "all_entry_keys_numeric": all(k.isdigit() for k in idx_keys),
            "entry_scalar_keys": s_keys,
            "entry_subdict_keys": sub_keys,
            "path_uses_escaped_double_backslash": double_bs,
            "uses_tab_kv_separator": ("\t\t" in raw),
            "apps_map_keys_and_values_all_digits": apps_digits,
        }
    if os.path.isdir(sa):
        acfs = sorted(fn for fn in os.listdir(sa) if fn.startswith("appmanifest_") and fn.endswith(".acf"))
        if acfs:
            with open(os.path.join(sa, acfs[0]), "r", encoding="utf-8", errors="replace") as fh:
                araw = fh.read()
            atree = parse_vdf_tree(araw)
            aroot = next(iter(atree.keys()), "")
            abody = atree.get(aroot, {}) if isinstance(atree.get(aroot), dict) else {}
            scalars = {k: classify_scalar(str(v)) for k, v in abody.items() if not isinstance(v, dict)}
            subs = sorted(k for k, v in abody.items() if isinstance(v, dict))
            out["sample_appmanifest_acf"] = {
                "present": True,
                "root_key": aroot,
                "uses_tab_kv_separator": ("\t\t" in araw),
                "scalar_keys_schema": scalars,
                "subsection_keys": subs,
            }

    ud = os.path.join(steam_dir, "userdata")
    if os.path.isdir(ud):
        uids = sorted(d for d in os.listdir(ud) if d.isdigit() and os.path.isdir(os.path.join(ud, d)))
        if uids:
            u0 = os.path.join(ud, uids[0])
            lcp = os.path.join(u0, "config", "localconfig.vdf")
            if os.path.isfile(lcp):
                with open(lcp, "r", encoding="utf-8", errors="replace") as fh:
                    lraw = fh.read()
                ltree = parse_vdf_tree(lraw)
                lrk = next(iter(ltree.keys()), "")
                cur = ltree.get(lrk, {})
                chain = [lrk]
                for seg in ("software", "valve", "steam", "apps"):
                    mk = next((k for k in cur if k.lower() == seg), None) if isinstance(cur, dict) else None
                    if mk is None:
                        break
                    chain.append(mk)
                    cur = cur[mk]
                out["localconfig_vdf"] = {"present": True, "root_key": lrk, "apps_hierarchy_exact_casing": chain}
            for sub in sorted(os.listdir(u0)):
                if sub.isdigit() and os.path.isfile(os.path.join(u0, sub, "remotecache.vdf")):
                    with open(os.path.join(u0, sub, "remotecache.vdf"), "r", encoding="utf-8", errors="replace") as fh:
                        rraw = fh.read()
                    rtree = parse_vdf_tree(rraw)
                    rrk = next(iter(rtree.keys()), "")
                    rbody = rtree.get(rrk, {}) if isinstance(rtree.get(rrk), dict) else {}
                    fkeys = []
                    for fv in rbody.values():
                        if isinstance(fv, dict) and fv:
                            fkeys = sorted(fv.keys())
                            break
                    out["remotecache_vdf"] = {
                        "present": True,
                        "root_key_is_numeric": rrk.isdigit(),
                        "top_scalars": sorted(k for k, v in rbody.items() if not isinstance(v, dict)),
                        "file_entry_keys": fkeys,
                    }
                    break
    return out


def probe_configs():
    up = os.environ.get("USERPROFILE", "")
    rad = os.environ.get("APPDATA", "")
    lad = os.environ.get("LOCALAPPDATA", "")
    pd = os.environ.get("ProgramData", r"C:\ProgramData")

    ps1 = {"present": False}
    for cand in (
        os.path.join(rad, "EmuDeck", "settings.ps1") if rad else "",
        os.path.join(up, "emudeck", "settings.ps1") if up else "",
    ):
        if cand and os.path.isfile(cand):
            with open(cand, "rb") as fh:
                bdata = fh.read()
            txt = bdata.decode("utf-8-sig", errors="replace")
            pvars = {}
            for raw_ln in txt.splitlines():
                m = re.match(r"^\$([A-Za-z0-9_]+)\s*=\s*(.+)$", raw_ln.strip())
                if m:
                    vn, rhs = m.group(1), m.group(2).strip()
                    if vn.lower().endswith(("path", "dir")):
                        qc = rhs[0] if (len(rhs) >= 2 and rhs[0] == rhs[-1] and rhs[0] in ("'", '"')) else "unquoted"
                        pvars[vn] = {"quote_char": qc}
            ps1 = {
                "present": True,
                "location_template": anonymize_path_template(cand),
                "has_utf8_bom": bdata.startswith(b"\xef\xbb\xbf"),
                "path_variables": pvars,
            }
            break

    es = {"present": False}
    for cand in (
        os.path.join(up, "EmuDeck", "EmulationStation-DE", "ES-DE", "settings", "es_settings.xml") if up else "",
        os.path.join(rad, "EmuDeck", "EmulationStation-DE", "ES-DE", "settings", "es_settings.xml") if rad else "",
        os.path.join(rad, "EmuDeck", "EmulationStation-DE", "settings", "es_settings.xml") if rad else "",
        os.path.join(up, "ES-DE", "settings", "es_settings.xml") if up else "",
    ):
        if cand and os.path.isfile(cand):
            with open(cand, "r", encoding="utf-8-sig", errors="replace") as fh:
                xtxt = fh.read()
            et_ok = True
            root_tag = None
            try:
                root_tag = ET.fromstring(xtxt.lstrip()).tag
            except ET.ParseError:
                et_ok = False
            es = {
                "present": True,
                "location_template": anonymize_path_template(cand),
                "et_fromstring_directly_succeeds": et_ok,
                "has_single_root_element": et_ok,
                "root_tag": root_tag,
                "has_rom_directory_string_tag": bool(
                    re.search(r'<string\s+[^>]*name=["\']ROMDirectory["\']', xtxt)
                ),
            }
            break

    uwp_present = False
    uwp_subdirs = []
    uwp_child = {}
    if lad and os.path.isdir(os.path.join(lad, "Packages")):
        for pkg in os.listdir(os.path.join(lad, "Packages")):
            if pkg.lower().startswith("b9eced6f.armourycratese_"):
                uwp_present = True
                lsp = os.path.join(lad, "Packages", pkg, "LocalState")
                if os.path.isdir(lsp):
                    uwp_subdirs = sorted(d for d in os.listdir(lsp) if os.path.isdir(os.path.join(lsp, d)))
                    for sub in ("ConsoleGameProfile", "GamePadCustomize", "GameLibrary", "AC_FDS"):
                        sp = os.path.join(lsp, sub)
                        if os.path.isdir(sp):
                            uwp_child[sub] = sorted(d for d in os.listdir(sp) if os.path.isdir(os.path.join(sp, d)))
                break

    acse = {
        "localappdata_asus_exists": bool(lad and os.path.isdir(os.path.join(lad, "ASUS"))),
        "localappdata_asus_subdirs": sorted(os.listdir(os.path.join(lad, "ASUS"))) if (lad and os.path.isdir(os.path.join(lad, "ASUS"))) else [],
        "programdata_asus_exists": bool(pd and os.path.isdir(os.path.join(pd, "ASUS"))),
        "uwp_package_present": uwp_present,
        "uwp_localstate_subdirs": uwp_subdirs,
        "uwp_profile_children": uwp_child,
    }
    return {"emudeck_settings_ps1": ps1, "es_de_settings_xml": es, "armoury_crate_se": acse}


def run_cli(cmd):
    try:
        p = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        first = p.stdout.strip().splitlines()[0].strip() if p.stdout.strip() else ""
        err_first = p.stderr.strip().splitlines()[0].strip() if p.stderr.strip() else ""
        return {
            "exists": True,
            "returncode": int(p.returncode),
            "stdout_first_line": anonymize_path_template(first),
            "stderr_first_line": anonymize_path_template(err_first),
            "stdout_all": p.stdout,
        }
    except FileNotFoundError:
        return {"exists": False, "returncode": 127, "stdout_first_line": "", "stderr_first_line": "", "stdout_all": ""}
    except Exception as exc:
        return {"exists": False, "returncode": -1, "error": type(exc).__name__, "stdout_first_line": "", "stderr_first_line": "", "stdout_all": ""}


def probe_clis():
    robo_zero = run_cli([
        "robocopy",
        r"C:\Windows\System32\OpenSSH",
        r"C:\Windows\System32\OpenSSH",
        "nonexistent_parity_000.none",
        "/L",
        "/NJH",
        "/NJS",
        "/NP",
    ])
    wh_py = run_cli(["where.exe", "python"])
    wh_py["paths_templates"] = [anonymize_path_template(ln.strip()) for ln in (wh_py.get("stdout_all") or "").splitlines() if ln.strip()]

    batt_xml_info = {"returncode": -1, "has_batteries_tag": False, "design_gt_zero": False, "full_gt_zero": False}
    batt_tmp = os.path.join(os.environ.get("TEMP") or r"C:\Windows\Temp", f"ally_parity_bat_{os.getpid()}.xml")
    try:
        bat_cli = run_cli(["powercfg", "/batteryreport", "/output", batt_tmp, "/xml"])
        batt_xml_info["returncode"] = bat_cli.get("returncode", -1)
        if os.path.isfile(batt_tmp):
            with open(batt_tmp, "r", encoding="utf-8", errors="replace") as bfh:
                bxml = bfh.read()
            bclean = re.sub(r'\sxmlns="[^"]+"', "", bxml, count=1)
            broot = ET.fromstring(bclean)
            bat_node = broot.find(".//Batteries/Battery")
            if bat_node is not None:
                batt_xml_info["has_batteries_tag"] = True
                d_txt = (bat_node.findtext("DesignCapacity") or "0").strip()
                f_txt = (bat_node.findtext("FullChargeCapacity") or "0").strip()
                batt_xml_info["design_gt_zero"] = d_txt.isdigit() and int(d_txt) > 0
                batt_xml_info["full_gt_zero"] = f_txt.isdigit() and int(f_txt) > 0
    except Exception as exc:
        batt_xml_info["error"] = type(exc).__name__
    finally:
        try:
            if os.path.exists(batt_tmp):
                os.remove(batt_tmp)
        except OSError:
            pass

    return {
        "which": {
            "winget": bool(shutil.which("winget")),
            "py": bool(shutil.which("py")),
            "python": bool(shutil.which("python")),
            "ludusavi": bool(shutil.which("ludusavi")),
            "robocopy": bool(shutil.which("robocopy")),
            "powercfg": bool(shutil.which("powercfg")),
            "sc": bool(shutil.which("sc") or shutil.which("sc.exe")),
            "netsh": bool(shutil.which("netsh") or shutil.which("netsh.exe")),
            "tasklist": bool(shutil.which("tasklist") or shutil.which("tasklist.exe")),
            "where": bool(shutil.which("where") or shutil.which("where.exe")),
        },
        "winget_version": run_cli(["winget", "--version"]),
        "py_3_version": run_cli(["py", "-3", "--version"]),
        "python_version": run_cli(["python", "--version"]),
        "ludusavi_version": run_cli(["ludusavi", "--version"]),
        "robocopy_empty_L": robo_zero,
        "powercfg_list": run_cli(["powercfg", "/list"]),
        "powercfg_getactivescheme": run_cli(["powercfg", "/getactivescheme"]),
        "powercfg_query_pbutton": run_cli(["powercfg", "/query", "SCHEME_CURRENT", "SUB_BUTTONS", "PBUTTONACTION"]),
        "powercfg_qh_pbutton": run_cli(["powercfg", "/qh", "SCHEME_CURRENT", "SUB_BUTTONS", "PBUTTONACTION"]),
        "powercfg_qh_rtcwake": run_cli([
            "powercfg",
            "/qh",
            "SCHEME_CURRENT",
            "238c9fa8-0aad-41ed-83f4-97be242c8f20",
            "bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d",
        ]),
        "powercfg_a": run_cli(["powercfg", "/a"]),
        "powercfg_waketimers": run_cli(["powercfg", "/waketimers"]),
        "powercfg_lastwake": run_cli(["powercfg", "/lastwake"]),
        "powercfg_requests": run_cli(["powercfg", "/requests"]),
        "powercfg_batteryreport_xml": batt_xml_info,
        "sc_query_sshd": run_cli(["sc.exe", "query", "sshd"]),
        "sc_query_missing": run_cli(["sc.exe", "query", "NonExistentAllySvc_000"]),
        "netsh_by_id_name": run_cli(["netsh", "advfirewall", "firewall", "show", "rule", "name=OpenSSH-Server-In-TCP", "verbose"]),
        "netsh_by_display_name": run_cli(["netsh", "advfirewall", "firewall", "show", "rule", "name=OpenSSH SSH Server (sshd)", "verbose"]),
        "tasklist_sshd": run_cli(["tasklist.exe", "/FI", "IMAGENAME eq sshd.exe", "/FO", "CSV", "/NH"]),
        "tasklist_explorer": run_cli(["tasklist.exe", "/FI", "IMAGENAME eq explorer.exe", "/FO", "CSV", "/NH"]),
        "tasklist_missing": run_cli(["tasklist.exe", "/FI", "IMAGENAME eq nonexistent_000.exe", "/FO", "CSV", "/NH"]),
        "where_python": wh_py,
        "where_missing": run_cli(["where.exe", "nonexistent_ally_bin_000"]),
    }


ct_info = probe_ctypes()
wreg, sdir = probe_winreg()
print(json.dumps({
    "runtime": {
        "version_info": {
            "major": sys.version_info.major,
            "minor": sys.version_info.minor,
            "micro": sys.version_info.micro,
        },
        "os_name": os.name,
        "sys_platform": sys.platform,
    },
    "ctypes": ct_info,
    "fs_semantics": probe_fs_semantics(ct_info.get("logical_drives_letters") or ["C"]),
    "winreg": wreg,
    "steam": probe_steam_files(sdir),
    "configs": probe_configs(),
    "clis": probe_clis(),
}))
"""


@dataclass(frozen=True)
class ParityDivergence:
    category: str
    surface: str
    field: str
    expected: Any
    actual: Any
    severity: str = "error"
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ParityAuditResult:
    target_name: str
    passed_checks: int = 0
    divergences: list[ParityDivergence] = field(default_factory=list)
    elapsed_seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return not any(d.severity == "error" for d in self.divergences)

    def check(
        self,
        cond: bool,
        *,
        category: str,
        surface: str,
        field_name: str,
        expected: Any,
        actual: Any,
        severity: str = "error",
        note: str = "",
    ) -> None:
        if cond:
            self.passed_checks += 1
        else:
            self.divergences.append(
                ParityDivergence(
                    category=category,
                    surface=surface,
                    field=field_name,
                    expected=expected,
                    actual=actual,
                    severity=severity,
                    note=note,
                )
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "target_name": self.target_name,
            "ok": self.ok,
            "passed_checks": self.passed_checks,
            "error_count": sum(1 for d in self.divergences if d.severity == "error"),
            "advisory_count": sum(1 for d in self.divergences if d.severity != "error"),
            "elapsed_seconds": round(self.elapsed_seconds, 3),
            "divergences": [d.to_dict() for d in self.divergences],
        }


def _json_type(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "bool"
    if isinstance(val, int):
        return "int"
    if isinstance(val, float):
        return "float"
    if isinstance(val, str):
        return "str"
    if isinstance(val, list):
        return "list"
    if isinstance(val, dict):
        return "dict"
    return type(val).__name__


def load_golden_schema(path: Path | None = None) -> dict[str, Any]:
    candidates = [
        path,
        HERE / "golden_ally_schema.json",
        HERE.parent / "parity_calibration" / "golden_ally_schema.json",
    ]
    for cand in candidates:
        if cand and cand.is_file():
            return json.loads(cand.read_text(encoding="utf-8"))
    raise FileNotFoundError("Could not locate golden_ally_schema.json")


def _validate_ps_json_surface(
    result: ParityAuditResult,
    *,
    surface_name: str,
    ps_query: str,
    transport: HandheldTransport,
    golden_surface: dict[str, Any],
    min_items: int = 1,
    allow_empty: bool = False,
) -> list[dict[str, Any]]:
    res = transport.run_powershell(ps_query, timeout=20)
    result.check(
        res.ok,
        category="powershell",
        surface=surface_name,
        field_name="exit_code",
        expected=0,
        actual=res.returncode,
        note=(res.stderr or "").strip()[:160],
    )
    if not res.ok:
        return []

    raw = res.stdout.strip()
    if not raw:
        result.check(
            allow_empty,
            category="powershell",
            surface=surface_name,
            field_name="top_level_json",
            expected="empty stdout" if allow_empty else "non-empty JSON",
            actual="empty stdout",
        )
        return []

    if allow_empty and min_items == 0 and raw == "[]":
        result.check(
            False,
            category="powershell_single_vs_array",
            surface=surface_name,
            field_name="empty_pipeline_json",
            expected="empty string '' (PS 5.1 `@() | ConvertTo-Json` emits nothing)",
            actual=raw,
        )
        return []

    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        result.check(
            False,
            category="powershell",
            surface=surface_name,
            field_name="json_parse",
            expected="valid JSON",
            actual=f"JSONDecodeError: {exc}",
        )
        return []

    if isinstance(parsed, dict):
        top_kind = "object"
        items = [parsed]
    elif isinstance(parsed, list):
        top_kind = "array"
        items = parsed
    else:
        top_kind = "scalar"
        items = []

    if not allow_empty and min_items > 0:
        result.check(
            len(items) >= min_items,
            category="powershell_item_count",
            surface=surface_name,
            field_name="returned_item_count",
            expected=f">= {min_items} item(s)",
            actual=f"{len(items)} (raw={raw[:80]!r})",
        )

    if len(items) == 0:
        result.check(
            raw == "",
            category="powershell_single_vs_array",
            surface=surface_name,
            field_name="top_level_shape_when_count_0",
            expected="empty string ''",
            actual=raw,
        )
    elif len(items) == 1:
        result.check(
            top_kind == "object",
            category="powershell_single_vs_array",
            surface=surface_name,
            field_name="top_level_shape_when_count_1",
            expected="object ({...})",
            actual=top_kind,
        )
    elif len(items) >= 2:
        result.check(
            top_kind == "array",
            category="powershell_single_vs_array",
            surface=surface_name,
            field_name="top_level_shape_when_count_ge_2",
            expected="array ([...])",
            actual=top_kind,
        )

    expected_keys = list(golden_surface.get("keys") or [])
    golden_fields = golden_surface.get("fields") or {}
    if items and isinstance(items[0], dict) and expected_keys:
        actual_keys = list(items[0].keys())
        missing_keys = [k for k in expected_keys if k not in actual_keys]
        result.check(
            not missing_keys,
            category="powershell_keys",
            surface=surface_name,
            field_name="selected_keys",
            expected=expected_keys,
            actual=actual_keys,
        )

        for k, fmeta in golden_fields.items():
            if k not in items[0]:
                continue
            allowed_jtypes = set(fmeta.get("json_types") or [])
            if fmeta.get("nullable"):
                allowed_jtypes.add("null")
            for idx, item in enumerate(items):
                if not isinstance(item, dict):
                    continue
                v = item.get(k)
                jt = _json_type(v)
                result.check(
                    jt in allowed_jtypes,
                    category="powershell_field_type",
                    surface=surface_name,
                    field_name=f"{k}[{idx}]",
                    expected=sorted(allowed_jtypes),
                    actual=f"{jt} ({v!r})",
                    note=f"Real Windows .NET type: {fmeta.get('dotnet_type')}",
                )
                pat = fmeta.get("sample_format_regex")
                if pat and isinstance(v, str) and pat not in ("^.+$", "^$"):
                    result.check(
                        bool(re.match(pat, v)),
                        category="powershell_field_format",
                        surface=surface_name,
                        field_name=f"{k}[{idx}]",
                        expected=f"regex {pat}",
                        actual=v,
                    )
    return [it for it in items if isinstance(it, dict)]


def audit_transport_parity(
    transport: HandheldTransport,
    golden: dict[str, Any],
    *,
    target_name: str = "",
    is_live_windows: bool = False,
) -> ParityAuditResult:
    t0 = time.monotonic()
    label = target_name or getattr(transport, "target_label", "handheld")
    res = ParityAuditResult(target_name=label)
    ps_gold = golden["powershell_surfaces"]
    mm_gold = golden["multimethod_crosschecks"]
    d1_gold = mm_gold["domain1_storage_partitions_filesystems"]
    d2_gold = mm_gold["domain2_hardware_bios_battery_drivers"]
    d3_gold = mm_gold["domain3_power_sleep_services_firewall_security"]
    d4_gold = mm_gold["domain4_processes_sessions_and_anticipated_features"]

    # --- PowerShell 5.1 empty vs InputObject vs single-item pipeline unroll checks ---
    empty_pipe = transport.run_powershell("@() | ConvertTo-Json -Compress", timeout=15)
    res.check(
        empty_pipe.ok and empty_pipe.stdout.strip() == "",
        category="powershell_quirks",
        surface="ConvertTo-Json",
        field_name="empty_array_piped",
        expected="'' (empty stdout)",
        actual=empty_pipe.stdout.strip(),
    )
    empty_in = transport.run_powershell("ConvertTo-Json -InputObject @() -Compress", timeout=15)
    res.check(
        empty_in.ok and empty_in.stdout.strip() == "[]",
        category="powershell_quirks",
        surface="ConvertTo-Json",
        field_name="empty_array_inputobject",
        expected="'[]'",
        actual=empty_in.stdout.strip(),
    )

    # --- DOMAIN 1: Storage, Partitions & Filesystems (Direct CIM + CDXML + Win32 WMI) ---
    dcim_gold = ps_gold["direct_cim_namespace_equivalents"]
    _validate_ps_json_surface(
        res,
        surface_name="DirectCIM:MSFT_PhysicalDisk",
        ps_query="Get-CimInstance -Namespace root/Microsoft/Windows/Storage -ClassName MSFT_PhysicalDisk | Select-Object DeviceId, FriendlyName, MediaType, BusType, HealthStatus, OperationalStatus, Size | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=dcim_gold["MSFT_PhysicalDisk"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="DirectCIM:MSFT_Volume",
        ps_query="Get-CimInstance -Namespace root/Microsoft/Windows/Storage -ClassName MSFT_Volume | Where-Object { $_.DriveLetter } | Select-Object DriveLetter, FileSystem, FileSystemLabel, DriveType, HealthStatus, OperationalStatus, SizeRemaining, Size | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=dcim_gold["MSFT_Volume"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="DirectCIM:MSFT_Partition",
        ps_query="Get-CimInstance -Namespace root/Microsoft/Windows/Storage -ClassName MSFT_Partition | Where-Object { $_.DriveLetter } | Select-Object DiskNumber, PartitionNumber, DriveLetter, Size, Type, GptType, IsBoot, IsSystem, IsOffline, IsReadOnly | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=dcim_gold["MSFT_Partition"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="DirectCIM:MSFT_Disk",
        ps_query="Get-CimInstance -Namespace root/Microsoft/Windows/Storage -ClassName MSFT_Disk | Select-Object Number, FriendlyName, BusType, PartitionStyle, HealthStatus, OperationalStatus, Size, IsBoot, IsSystem, IsReadOnly | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=dcim_gold["MSFT_Disk"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="DirectCIM:MSFT_StorageReliabilityCounter",
        ps_query="Get-CimInstance -Namespace root/Microsoft/Windows/Storage -ClassName MSFT_StorageReliabilityCounter | Select-Object DeviceId, Temperature, Wear | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=d1_gold["direct_cim_MSFT_StorageReliabilityCounter"],
        min_items=0,
        allow_empty=True,
    )

    # Storage CDXML cmdlets (String-projected enum values)
    _validate_ps_json_surface(
        res,
        surface_name="Get-PhysicalDisk",
        ps_query="Get-PhysicalDisk | Select-Object DeviceId, FriendlyName, MediaType, BusType, HealthStatus, OperationalStatus, Size | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Get-PhysicalDisk"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="Get-Volume",
        ps_query="Get-Volume | Where-Object { $_.DriveLetter } | Select-Object DriveLetter, FileSystem, FileSystemLabel, DriveType, HealthStatus, OperationalStatus, SizeRemaining, Size | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Get-Volume"],
    )
    part_items = _validate_ps_json_surface(
        res,
        surface_name="Get-Partition",
        ps_query="Get-Partition | Where-Object { $_.DriveLetter } | Select-Object DiskNumber, PartitionNumber, DriveLetter, Size, Type, GptType, IsBoot, IsSystem, IsOffline, IsReadOnly | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Get-Partition"],
    )
    disk_items = _validate_ps_json_surface(
        res,
        surface_name="Get-Disk",
        ps_query="Get-Disk | Select-Object Number, FriendlyName, BusType, PartitionStyle, HealthStatus, OperationalStatus, Size, IsBoot, IsSystem, IsReadOnly | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Get-Disk"],
    )
    c_part = next((p for p in part_items if str(p.get("DriveLetter") or "").upper() == "C"), None)
    disk0 = next((d for d in disk_items if d.get("Number") == 0), None)
    if c_part and disk0:
        res.check(
            c_part.get("IsBoot") is True and c_part.get("IsSystem") is False and disk0.get("IsSystem") is True,
            category="uefi_gpt_partition_quirk",
            surface="Get-Partition + Get-Disk",
            field_name="C_Partition.IsSystem_vs_Disk0.IsSystem",
            expected="C: IsBoot=True, IsSystem=False; Disk 0 IsSystem=True",
            actual=f"C: IsBoot={c_part.get('IsBoot')}, IsSystem={c_part.get('IsSystem')}; Disk0 IsSystem={disk0.get('IsSystem')}",
        )

    # Storage Win32 WMI (root/cimv2)
    ld_items = _validate_ps_json_surface(
        res,
        surface_name="Win32_LogicalDisk",
        ps_query="Get-CimInstance Win32_LogicalDisk -Filter \"DriveType=2 OR DriveType=3\" | Select-Object DeviceID, DriveType, FileSystem, FreeSpace, Size, MediaType | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=d1_gold["win32_wmi_Win32_LogicalDisk"],
    )
    if ld_items:
        res.check(
            all(str(x.get("DeviceID") or "").endswith(":") for x in ld_items),
            category="wmi_storage_crosscheck",
            surface="Win32_LogicalDisk",
            field_name="DeviceID_colon_suffix",
            expected="['C:', ...] (trailing colon unlike MSFT_Volume.DriveLetter 'C')",
            actual=[x.get("DeviceID") for x in ld_items],
        )
    _validate_ps_json_surface(
        res,
        surface_name="Win32_DiskDrive",
        ps_query="Get-CimInstance Win32_DiskDrive | Select-Object Index, DeviceID, Model, InterfaceType, MediaType, Partitions, Size, Status | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=d1_gold["win32_wmi_Win32_DiskDrive"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="Win32_DiskPartition",
        ps_query="Get-CimInstance Win32_DiskPartition | Select-Object DiskIndex, Index, DeviceID, Bootable, BootPartition, PrimaryPartition, Size, StartingOffset, Type | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=d1_gold["win32_wmi_Win32_DiskPartition"],
    )

    # --- DOMAIN 2: Hardware, BIOS, Battery Health & Drivers ---
    _validate_ps_json_surface(
        res,
        surface_name="Win32_ComputerSystem",
        ps_query="Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer, Model, SystemFamily, TotalPhysicalMemory | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Win32_ComputerSystem"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="Win32_OperatingSystem",
        ps_query="Get-CimInstance Win32_OperatingSystem | Select-Object Caption, BuildNumber, Version, OSArchitecture | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Win32_OperatingSystem"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="Win32_BIOS",
        ps_query="Get-CimInstance Win32_BIOS | Select-Object SMBIOSBIOSVersion, Manufacturer, Version, ReleaseDate | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Win32_BIOS"],
    )
    bat_items = _validate_ps_json_surface(
        res,
        surface_name="Win32_Battery",
        ps_query="Get-CimInstance Win32_Battery | Select-Object EstimatedChargeRemaining, BatteryStatus, DesignCapacity, FullChargeCapacity | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Win32_Battery"],
    )
    if bat_items:
        res.check(
            bat_items[0].get("DesignCapacity") is None and bat_items[0].get("FullChargeCapacity") is None,
            category="wmi_quirk",
            surface="Win32_Battery",
            field_name="DesignCapacity/FullChargeCapacity",
            expected="None (null on modern ACPI Win32_Battery)",
            actual=(bat_items[0].get("DesignCapacity"), bat_items[0].get("FullChargeCapacity")),
        )
    _validate_ps_json_surface(
        res,
        surface_name="Win32_VideoController",
        ps_query="Get-CimInstance Win32_VideoController | Select-Object Name, DriverVersion, DriverDate, AdapterCompatibility, Status | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Win32_VideoController"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="Win32_NetworkAdapter",
        ps_query="Get-CimInstance Win32_NetworkAdapter -Filter \"PhysicalAdapter=True\" | Select-Object DeviceID, Name, NetConnectionID, Manufacturer, AdapterType, PhysicalAdapter, NetEnabled, Speed | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=d2_gold["win32_wmi_Win32_NetworkAdapter_physical"],
    )
    if not is_live_windows:
        _validate_ps_json_surface(
            res,
            surface_name="Win32_PnPSignedDriver",
            ps_query="Get-CimInstance Win32_PnPSignedDriver | Select-Object DeviceName, DriverVersion, DriverProviderName, DriverDate, DeviceClass | ConvertTo-Json -Compress",
            transport=transport,
            golden_surface=ps_gold["Win32_PnPSignedDriver"],
        )

    # root\wmi Battery cross-check: Get-CimInstance (empty on BatteryStaticData) vs Get-WmiObject (DCOM succeeds!)
    _validate_ps_json_surface(
        res,
        surface_name="BatteryStaticData_GetCimInstance_MI",
        ps_query="Get-CimInstance -Namespace root/wmi -ClassName BatteryStaticData | Select-Object DesignedCapacity, Tag | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["anticipated_features"]["BatteryStaticData_root_wmi"],
        min_items=0,
        allow_empty=True,
    )
    _validate_ps_json_surface(
        res,
        surface_name="BatteryStaticData_GetWmiObject_DCOM",
        ps_query="Get-WmiObject -Namespace root\\wmi -Class BatteryStaticData | Select-Object DesignedCapacity, Tag, Chemistry, CriticalBias | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=d2_gold["root_wmi_BatteryStaticData_via_GetWmiObject_DCOM"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="BatteryFullChargedCapacity_root_wmi",
        ps_query="Get-CimInstance -Namespace root\\wmi -ClassName BatteryFullChargedCapacity | Select-Object FullChargedCapacity, Tag | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["anticipated_features"]["BatteryFullChargedCapacity_root_wmi"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="BatteryStatus_root_wmi",
        ps_query="Get-CimInstance -Namespace root/wmi -ClassName BatteryStatus | Select-Object Active, Charging, Critical, Discharging, PowerOnline, RemainingCapacity, Tag, Voltage, ChargeRate, DischargeRate | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=d2_gold["root_wmi_BatteryStatus"],
    )

    # --- DOMAIN 3: Services, Firewall & Security (Multi-Method PowerShell) ---
    _validate_ps_json_surface(
        res,
        surface_name="Get-MpComputerStatus",
        ps_query="Get-MpComputerStatus | Select-Object AntivirusEnabled, AMServiceEnabled, AntispywareEnabled, BehaviorMonitorEnabled, RealTimeProtectionEnabled | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Get-MpComputerStatus"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="Get-Service_sshd",
        ps_query="Get-Service sshd | Select-Object Name, DisplayName, Status, StartType | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Get-Service_sshd"],
    )
    w32_sshd = _validate_ps_json_surface(
        res,
        surface_name="Win32_Service_sshd",
        ps_query="Get-CimInstance Win32_Service -Filter \"Name='sshd'\" | Select-Object Name, DisplayName, State, StartMode, Status, StartName, ProcessId, Started | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=d3_gold["win32_wmi_Win32_Service_sshd"],
    )
    if w32_sshd:
        res.check(
            w32_sshd[0].get("State") == "Running" and w32_sshd[0].get("StartMode") == "Auto",
            category="service_crosscheck",
            surface="Win32_Service_vs_Get-Service",
            field_name="State_and_StartMode",
            expected=("Running", "Auto"),
            actual=(w32_sshd[0].get("State"), w32_sshd[0].get("StartMode")),
        )

    # Firewall: CDXML wildcard `-DisplayName 'OpenSSH*'`, CDXML `-Name 'OpenSSH-Server-In-TCP'`,
    # Direct CIM by `Name=...` (empty!) vs Direct CIM by `InstanceID=...` (`Name` is null!)
    fw_wild = transport.run_powershell(
        "Get-NetFirewallRule -DisplayName 'OpenSSH*' | Select-Object Name, DisplayName, Enabled, Direction, Action, Profile | ConvertTo-Json -Compress",
        timeout=20,
    )
    fw_wild_items: list[Any] = []
    if fw_wild.ok and fw_wild.stdout.strip():
        try:
            fwp = json.loads(fw_wild.stdout.strip())
            fw_wild_items = [fwp] if isinstance(fwp, dict) else (fwp if isinstance(fwp, list) else [])
        except json.JSONDecodeError:
            fw_wild_items = []
    res.check(
        fw_wild.ok and len(fw_wild_items) >= 1,
        category="powershell_wildcard",
        surface="Get-NetFirewallRule",
        field_name="-DisplayName 'OpenSSH*'",
        expected=">= 1 matching OpenSSH rule object",
        actual=fw_wild.stdout.strip() or f"(empty, rc={fw_wild.returncode})",
    )
    _validate_ps_json_surface(
        res,
        surface_name="Get-NetFirewallRule_OpenSSH",
        ps_query="Get-NetFirewallRule -Name 'OpenSSH-Server-In-TCP' | Select-Object Name, DisplayName, Enabled, Direction, Action, Profile | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Get-NetFirewallRule_OpenSSH"],
    )
    _validate_ps_json_surface(
        res,
        surface_name="DirectCIM:MSFT_NetFirewallRule_by_Name_empty",
        ps_query="Get-CimInstance -Namespace root/StandardCimv2 -ClassName MSFT_NetFirewallRule -Filter \"Name='OpenSSH-Server-In-TCP'\" | Select-Object Name, DisplayName | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=dcim_gold["MSFT_NetFirewallRule"],
        min_items=0,
        allow_empty=True,
    )
    cim_fw_id = _validate_ps_json_surface(
        res,
        surface_name="DirectCIM:MSFT_NetFirewallRule_by_InstanceID",
        ps_query="Get-CimInstance -Namespace root/StandardCimv2 -ClassName MSFT_NetFirewallRule -Filter \"InstanceID='OpenSSH-Server-In-TCP'\" | Select-Object InstanceID, Name, DisplayName, Enabled, Direction, Action, Profiles | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=d3_gold["direct_cim_MSFT_NetFirewallRule_by_InstanceID"],
    )
    if cim_fw_id:
        res.check(
            cim_fw_id[0].get("InstanceID") == "OpenSSH-Server-In-TCP" and cim_fw_id[0].get("Name") is None,
            category="firewall_crosscheck",
            surface="MSFT_NetFirewallRule",
            field_name="InstanceID_vs_null_Name",
            expected=("OpenSSH-Server-In-TCP", None),
            actual=(cim_fw_id[0].get("InstanceID"), cim_fw_id[0].get("Name")),
        )
    _validate_ps_json_surface(
        res,
        surface_name="Get-NetConnectionProfile",
        ps_query="Get-NetConnectionProfile | Select-Object InterfaceAlias, NetworkCategory, IPv4Connectivity, IPv6Connectivity | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface=ps_gold["Get-NetConnectionProfile"],
    )

    hb_ps = transport.run_powershell(
        "Get-ItemProperty -Path 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\Session Manager\\Power' -Name HiberbootEnabled | Select-Object HiberbootEnabled | ConvertTo-Json -Compress",
        timeout=15,
    )
    res.check(
        hb_ps.ok and bool(re.match(ps_gold["HKLM_Power_HiberbootEnabled"]["select_object_json_format_regex"], hb_ps.stdout.strip())),
        category="powershell_registry",
        surface="HKLM_Power_HiberbootEnabled",
        field_name="HiberbootEnabled",
        expected=ps_gold["HKLM_Power_HiberbootEnabled"]["select_object_json_format_regex"],
        actual=hb_ps.stdout.strip(),
    )
    sac_ps = transport.run_powershell(
        "Get-ItemProperty -Path 'HKLM:\\SYSTEM\\CurrentControlSet\\Control\\CI\\Policy' -Name VerifiedAndReputablePolicyState -ErrorAction SilentlyContinue | Select-Object VerifiedAndReputablePolicyState | ConvertTo-Json -Compress",
        timeout=15,
    )
    sac_ok = False
    if sac_ps.ok:
        stxt = sac_ps.stdout.strip()
        if stxt == "":
            sac_ok = True
        else:
            try:
                sobj = json.loads(stxt)
                sac_ok = isinstance(sobj, dict) and sobj.get("VerifiedAndReputablePolicyState") in (0, 1, 2, None)
            except json.JSONDecodeError:
                sac_ok = False
    res.check(
        sac_ok,
        category="powershell_registry",
        surface="HKLM_CI_Policy",
        field_name="VerifiedAndReputablePolicyState",
        expected='{"VerifiedAndReputablePolicyState": 0|1|2|null} or empty',
        actual=sac_ps.stdout.strip(),
    )

    # --- DOMAIN 4: Processes, Session Isolation & ASUS/Xbox Services (PowerShell) ---
    gp_items = _validate_ps_json_surface(
        res,
        surface_name="Get-Process_SessionIsolation",
        ps_query="Get-Process -Name System, sshd, explorer | Select-Object ProcessName, Id, SI, SessionId, Path | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface={
            "keys": ["ProcessName", "Id", "SI", "SessionId", "Path"],
            "fields": {
                "ProcessName": {"json_types": ["str"], "nullable": False, "dotnet_type": "System.String"},
                "Id": {"json_types": ["int"], "nullable": False, "dotnet_type": "System.Int32"},
                "SI": {"json_types": ["int"], "nullable": False, "dotnet_type": "System.Int32"},
                "SessionId": {"json_types": ["int"], "nullable": False, "dotnet_type": "System.Int32"},
                "Path": {"json_types": ["str", "null"], "nullable": True, "dotnet_type": "System.String"},
            },
        },
    )
    if gp_items:
        by_pn = {str(p.get("ProcessName") or "").lower(): p for p in gp_items}
        res.check(
            "system" in by_pn
            and by_pn["system"].get("Path") is None
            and by_pn.get("sshd", {}).get("SessionId") == 0
            and by_pn.get("explorer", {}).get("SessionId") == 1,
            category="process_session_isolation",
            surface="Get-Process",
            field_name="System_null_Path_and_Session0_vs_Session1",
            expected="System(Path=None, SessionId=0), sshd(SessionId=0), explorer(SessionId=1), no .exe suffix",
            actual=by_pn,
        )

    wp_items = _validate_ps_json_surface(
        res,
        surface_name="Win32_Process_SessionIsolation",
        ps_query="Get-CimInstance Win32_Process -Filter \"Name='System' OR Name='sshd.exe' OR Name='explorer.exe'\" | Select-Object Name, ProcessId, SessionId, ExecutablePath | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface={
            "keys": ["Name", "ProcessId", "SessionId", "ExecutablePath"],
            "fields": {
                "Name": {"json_types": ["str"], "nullable": False, "dotnet_type": "System.String"},
                "ProcessId": {"json_types": ["int"], "nullable": False, "dotnet_type": "System.UInt32"},
                "SessionId": {"json_types": ["int"], "nullable": False, "dotnet_type": "System.UInt32"},
                "ExecutablePath": {"json_types": ["str", "null"], "nullable": True, "dotnet_type": "System.String"},
            },
        },
    )
    if wp_items:
        by_wn = {str(p.get("Name") or "").lower(): p for p in wp_items}
        res.check(
            "sshd.exe" in by_wn
            and "explorer.exe" in by_wn
            and by_wn.get("system", {}).get("ExecutablePath") is None,
            category="process_session_isolation",
            surface="Win32_Process",
            field_name="Name_with_exe_and_System_null_ExecutablePath",
            expected="sshd.exe(SessionId=0), explorer.exe(SessionId=1), System(ExecutablePath=None)",
            actual=by_wn,
        )

    asus_svcs = _validate_ps_json_surface(
        res,
        surface_name="Win32_Service_ASUS_and_Xbox",
        ps_query="Get-CimInstance Win32_Service -Filter \"Name LIKE 'Armoury%' OR Name LIKE 'ASUS%' OR Name LIKE 'GamingServices%' OR Name LIKE 'Xbox%'\" | Select-Object Name, DisplayName, State, StartMode | ConvertTo-Json -Compress",
        transport=transport,
        golden_surface={
            "keys": ["Name", "DisplayName", "State", "StartMode"],
            "fields": {
                "Name": {"json_types": ["str"], "nullable": False, "dotnet_type": "System.String"},
                "DisplayName": {"json_types": ["str"], "nullable": False, "dotnet_type": "System.String"},
                "State": {"json_types": ["str"], "nullable": False, "dotnet_type": "System.String"},
                "StartMode": {"json_types": ["str"], "nullable": False, "dotnet_type": "System.String"},
            },
        },
    )
    svc_names = {str(s.get("Name") or "") for s in asus_svcs}
    res.check(
        {"ArmouryCrateSEService", "ArmouryCrateControlInterface", "GamingServices", "XboxService"}.issubset(svc_names),
        category="anticipated_features",
        surface="Win32_Service_ASUS_and_Xbox",
        field_name="core_handheld_services_present",
        expected=["ArmouryCrateControlInterface", "ArmouryCrateSEService", "GamingServices", "XboxService"],
        actual=sorted(svc_names),
    )

    sa_ps = transport.run_powershell(
        "Test-Path 'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Explorer\\StartupApproved\\Run'",
        timeout=15,
    )
    res.check(
        sa_ps.ok and sa_ps.stdout.strip().lower() == "true",
        category="anticipated_features",
        surface="Windows_Startup_Registry",
        field_name="HKCU_Explorer_StartupApproved_Run_exists",
        expected="True",
        actual=sa_ps.stdout.strip() or f"rc={sa_ps.returncode}",
    )

    # --- PYTHON + FILESYSTEM SEMANTICS + WINREG + VDF/ACF + CLIS BATCH PROBE ---
    py_res = transport.run_python(REMOTE_PY_PARITY_PROBE, timeout=25)
    res.check(
        py_res.ok and bool(py_res.stdout.strip()),
        category="python",
        surface="run_python_batch",
        field_name="exit_code",
        expected=0,
        actual=py_res.returncode,
        note=(py_res.stderr or "").strip()[:200],
    )
    if not py_res.ok or not py_res.stdout.strip():
        res.elapsed_seconds = time.monotonic() - t0
        return res

    py_data = json.loads(py_res.stdout.strip())
    py_gold = golden["python_surfaces"]

    rt = py_data["runtime"]
    res.check(rt["os_name"] == "nt", category="python_runtime", surface="os.name", field_name="os.name", expected="nt", actual=rt["os_name"])
    res.check(
        rt["sys_platform"] == "win32",
        category="python_runtime",
        surface="sys.platform",
        field_name="sys.platform",
        expected="win32",
        actual=rt["sys_platform"],
    )

    # ctypes.windll.kernel32
    ct = py_data["ctypes"]
    ct_gold = py_gold["ctypes_windll_kernel32"]
    res.check(
        ct.get("available") is True and ct.get("logical_drives_mask_py_type") == "int",
        category="ctypes",
        surface="GetLogicalDrives",
        field_name="return_type",
        expected="int",
        actual=ct.get("logical_drives_mask_py_type"),
    )
    c_drv = (ct.get("drives") or {}).get("C") or {}
    c_vinfo = c_drv.get("volume_info") or {}
    gold_ntfs_flags = ct_gold["drives"]["C"]["volume_info"]["fs_flags_int"]
    res.check(
        c_drv.get("drive_type_int") == 3 and c_vinfo.get("fs_name") == "NTFS" and (c_vinfo.get("fs_flags_int", 0) & 0x88) == 0x88,
        category="ctypes",
        surface="GetVolumeInformationW(C:\\ NTFS)",
        field_name="fs_flags_hex",
        expected=f"0x{gold_ntfs_flags:08X} (incl. FILE_PERSISTENT_ACLS|FILE_SUPPORTS_REPARSE_POINTS)",
        actual=c_vinfo.get("fs_flags_hex"),
    )
    d_drv = (ct.get("drives") or {}).get("D")
    if d_drv and d_drv.get("space_ok_return") == 1:
        d_vinfo = d_drv.get("volume_info") or {}
        if d_vinfo.get("fs_name") == "exFAT":
            gold_exfat_flags = ct_gold["drives"]["D"]["volume_info"]["fs_flags_int"]
            res.check(
                d_drv.get("drive_type_int") == 2 and d_vinfo.get("fs_flags_int", 0) > 0 and (d_vinfo.get("fs_flags_int", 0) & 0x88) == 0,
                category="ctypes",
                surface="GetVolumeInformationW(D:\\ exFAT)",
                field_name="drive_type_and_fs_flags",
                expected=f"drive_type=2, flags=0x{gold_exfat_flags:08X}",
                actual=(d_drv.get("drive_type_int"), d_vinfo.get("fs_flags_hex")),
            )

    # Python Windows 11 25H2 filesystem & junction semantics
    fss = py_data["fs_semantics"]
    res.check(
        fss["has_st_file_attributes"] is True and fss["has_st_reparse_tag"] is True,
        category="fs_semantics",
        surface="os.stat/os.lstat",
        field_name="st_file_attributes_and_st_reparse_tag",
        expected=(True, True),
        actual=(fss["has_st_file_attributes"], fss["has_st_reparse_tag"]),
    )
    res.check(
        fss["case_insensitivity"]["lowercase_system_exe_exists"] is True
        and fss["case_insensitivity"]["normcase_upper_forward_slash"] == r"c:\windows\system32"
        and fss["case_insensitivity"]["samefile_mixed_case_and_slashes"] is True,
        category="fs_semantics",
        surface="case_insensitivity",
        field_name="exists_normcase_samefile",
        expected=(True, r"c:\windows\system32", True),
        actual=fss["case_insensitivity"],
    )
    if fss["drive_d_semantics"].get("has_d"):
        ds = fss["drive_d_semantics"]
        res.check(
            ds.get("abspath_D_colon") == "D:\\" and ds.get("isdir_D_colon") is True and ds.get("stat_D_colon_ok") is True,
            category="fs_semantics",
            surface="D:_vs_D:\\",
            field_name="bare_drive_colon_stat_and_abspath",
            expected=("D:\\", True, True),
            actual=(ds.get("abspath_D_colon"), ds.get("isdir_D_colon"), ds.get("stat_D_colon_ok")),
        )
    cj = fss["c_to_c_junction"]
    res.check(
        cj.get("lexists") is True
        and cj.get("has_reparse_bit_0x400") is True
        and cj.get("is_mount_point_0xA0000003") is True
        and cj.get("os_path_islink") is False
        and cj.get("readlink_ok") is True
        and cj.get("readlink_extended_prefix") is True
        and cj.get("follow_ok") is True,
        category="fs_semantics",
        surface="C:\\Users\\Default User (NTFS junction)",
        field_name="reparse_islink_readlink_semantics",
        expected="reparse=0x400, tag=0xA0000003, islink=False, readlink='\\\\?\\...', follow_ok=True",
        actual=cj,
    )
    cdj = fss["c_to_d_exfat_junction"]
    if cdj.get("found"):
        res.check(
            cdj.get("has_reparse_bit_0x400") is True
            and cdj.get("os_path_islink") is False
            and cdj.get("readlink_ok") is True
            and cdj.get("follow_ok") is False
            and cdj.get("follow_winerror") == 448,
            category="fs_semantics_win11_25h2",
            surface="EmuDeck C:(NTFS)->D:(exFAT) junction in elevated Session 0",
            field_name="ERROR_UNTRUSTED_MOUNT_POINT_winerror_448",
            expected="islink=False, readlink_ok=True, follow_ok=False, winerror=448",
            actual=cdj,
        )

    # winreg multi-surface checks
    wr = py_data["winreg"]
    wr_gold = py_gold["winreg"]
    res.check(
        wr["hklm_windows_nt_currentversion"]["ProductName"].get("val")
        == wr_gold["hklm_windows_nt_currentversion"]["ProductName"]["value"],
        category="winreg",
        surface="HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion",
        field_name="ProductName",
        expected=wr_gold["hklm_windows_nt_currentversion"]["ProductName"]["value"],
        actual=wr["hklm_windows_nt_currentversion"]["ProductName"].get("val"),
    )
    res.check(
        wr["hklm_windows_nt_currentversion"]["UBR"].get("exists") is True
        and wr["hklm_windows_nt_currentversion"]["UBR"].get("regtype") == 4,
        category="winreg",
        surface="HKLM\\SOFTWARE\\Microsoft\\Windows NT\\CurrentVersion",
        field_name="UBR",
        expected="exists=True, regtype=4 (REG_DWORD)",
        actual=wr["hklm_windows_nt_currentversion"]["UBR"],
    )
    res.check(
        wr["gpu_class_0000"].get("exists") is True
        and wr["gpu_class_0000"]["values"].get("DriverDateData", {}).get("regtype") == 3
        and wr["gpu_class_0000"]["values"].get("HardwareInformation.qwMemorySize", {}).get("regtype") == 11,
        category="winreg",
        surface="GPU_Display_Class_0000",
        field_name="DriverDateData_REG_BINARY_and_qwMemorySize_REG_QWORD",
        expected="DriverDateData=REG_BINARY(3), qwMemorySize=REG_QWORD(11)",
        actual=wr["gpu_class_0000"],
    )
    res.check(
        wr["wifi_class_mt7922"].get("exists") is True
        and wr["wifi_class_mt7922"]["values"].get("LowPowerEnable", {}).get("regtype") == 1,
        category="winreg",
        surface="WiFi_Net_Class_MT7922",
        field_name="LowPowerEnable_REG_SZ",
        expected="exists=True, LowPowerEnable regtype=1 (REG_SZ)",
        actual=wr["wifi_class_mt7922"],
    )
    sa_wr = wr["startup_approved_run"]
    res.check(
        sa_wr.get("exists") is True
        and all(v.get("regtype") == 3 and v.get("py_type") == "bytes" and v.get("byte_len") == 12 for v in sa_wr.get("values", {}).values())
        and len(sa_wr.get("values", {})) >= 1,
        category="winreg",
        surface="Explorer\\StartupApproved\\Run",
        field_name="REG_BINARY_12_byte_entries",
        expected=">=1 entry with regtype=3 (REG_BINARY), py_type='bytes', byte_len=12",
        actual=sa_wr,
    )
    res.check(
        wr["hkcu_gamebar"].get("exists") is True
        and wr["hkcu_gameconfigstore"].get("exists") is True
        and wr["hklm_gamingservices"].get("exists") is True,
        category="winreg_anticipated",
        surface="Xbox_GameBar_GameConfigStore_GamingServices",
        field_name="keys_present",
        expected=(True, True, True),
        actual=(wr["hkcu_gamebar"].get("exists"), wr["hkcu_gameconfigstore"].get("exists"), wr["hklm_gamingservices"].get("exists")),
    )
    if wr["hkcu_moonlight"].get("exists"):
        ml_vals = wr["hkcu_moonlight"].get("values") or {}
        res.check(
            ml_vals.get("fps", {}).get("regtype") == 4
            and ml_vals.get("bitrate", {}).get("regtype") == 4
            and ml_vals.get("framepacing", {}).get("regtype") == 1
            and ml_vals.get("vsync", {}).get("regtype") == 1,
            category="winreg_anticipated",
            surface="Moonlight_QSettings",
            field_name="DWORD_numerics_vs_REG_SZ_booleans",
            expected="fps/bitrate=REG_DWORD(4), framepacing/vsync=REG_SZ(1)",
            actual={k: ml_vals.get(k) for k in ("fps", "bitrate", "framepacing", "vsync")},
        )

    hkcu_sp = wr["hkcu_valve_steam_steampath"]
    if hkcu_sp.get("exists"):
        res.check(
            hkcu_sp.get("regtype") == 1 and hkcu_sp.get("uses_forward_slash") is True and hkcu_sp.get("drive_letter_case") == "lower",
            category="winreg",
            surface="HKCU\\Software\\Valve\\Steam",
            field_name="SteamPath_format",
            expected="lowercase drive + forward slashes ('c:/program files (x86)/steam')",
            actual=hkcu_sp,
        )
        res.check(
            wr["hklm_wow6432_valve_steam_installpath"].get("exists") is True
            and wr["hklm_wow6432_valve_steam_steampath"].get("exists") is False
            and wr["hklm_wow6432_valve_steam_steampath"].get("winerror") == 2,
            category="winreg",
            surface="HKLM\\SOFTWARE\\WOW6432Node\\Valve\\Steam",
            field_name="InstallPath_vs_missing_SteamPath_winerror_2",
            expected="InstallPath=True, SteamPath=False (winerror=2)",
            actual={
                "InstallPath": wr["hklm_wow6432_valve_steam_installpath"].get("exists"),
                "SteamPath": wr["hklm_wow6432_valve_steam_steampath"],
            },
        )

    gog_reg = wr["hklm_wow6432_gog_games"]
    if not gog_reg.get("exists"):
        res.check(
            gog_reg.get("error_class") == "FileNotFoundError" and gog_reg.get("errno") == 2 and gog_reg.get("winerror") == 2,
            category="winreg",
            surface="HKLM\\SOFTWARE\\WOW6432Node\\GOG.com\\Games",
            field_name="missing_key_winerror_2",
            expected="FileNotFoundError(errno=2, winerror=2)",
            actual=gog_reg,
        )

    # Steam VDF, ACF, localconfig.vdf & remotecache.vdf
    st_files = py_data["steam"]
    vdf_gold = py_gold["steam_vdf_and_acf"]["libraryfolders_vdf"]
    acf_gold = py_gold["steam_vdf_and_acf"]["sample_appmanifest_acf"]
    if st_files["libraryfolders_vdf"].get("present"):
        vdf = st_files["libraryfolders_vdf"]
        res.check(
            vdf["root_key"] == vdf_gold["root_key"]
            and set(vdf_gold["entry_scalar_keys"]).issubset(set(vdf["entry_scalar_keys"]))
            and vdf["path_uses_escaped_double_backslash"] is True,
            category="steam_vdf",
            surface="libraryfolders.vdf",
            field_name="structure_and_keys",
            expected=vdf_gold["entry_scalar_keys"],
            actual=vdf,
        )
    if st_files["sample_appmanifest_acf"].get("present"):
        acf = st_files["sample_appmanifest_acf"]
        expected_acf_keys = set(acf_gold["scalar_keys_schema"].keys())
        actual_acf_keys = set(acf["scalar_keys_schema"].keys())
        res.check(
            acf["root_key"] == "AppState" and expected_acf_keys.issubset(actual_acf_keys),
            category="steam_acf",
            surface="appmanifest_*.acf",
            field_name="scalar_keys",
            expected=sorted(expected_acf_keys),
            actual=sorted(actual_acf_keys),
        )
    if st_files["localconfig_vdf"].get("present"):
        lc = st_files["localconfig_vdf"]
        expected_chain = d4_gold["steam_userdata_vdf_schemas"]["localconfig_vdf"]["apps_hierarchy_exact_casing"]
        res.check(
            lc["apps_hierarchy_exact_casing"] == expected_chain,
            category="steam_userdata",
            surface="localconfig.vdf",
            field_name="apps_hierarchy_exact_casing",
            expected=expected_chain,
            actual=lc["apps_hierarchy_exact_casing"],
        )
    if st_files["remotecache_vdf"].get("present"):
        rc_vdf = st_files["remotecache_vdf"]
        expected_rc_fkeys = set(d4_gold["steam_userdata_vdf_schemas"]["remotecache_vdf"]["per_file_entry_keys_schema"].keys())
        res.check(
            rc_vdf["root_key_is_numeric"] is True and expected_rc_fkeys.issubset(set(rc_vdf["file_entry_keys"])),
            category="steam_userdata",
            surface="remotecache.vdf",
            field_name="per_file_entry_keys",
            expected=sorted(expected_rc_fkeys),
            actual=rc_vdf,
        )

    # EmuDeck, ES-DE & ASUS Armoury Crate SE folder skeleton
    cfgs = py_data["configs"]
    cfg_gold = py_gold["handheld_configs"]
    if cfgs["emudeck_settings_ps1"].get("present"):
        ps1 = cfgs["emudeck_settings_ps1"]
        ps1_gold = cfg_gold["emudeck_settings_ps1"]
        res.check(
            ps1["location_template"] == ps1_gold["location_template"]
            and ps1["has_utf8_bom"] is True
            and ps1["path_variables"].get("emulationPath", {}).get("quote_char") == '"',
            category="emudeck",
            surface="settings.ps1",
            field_name="bom_and_double_quotes",
            expected={"location": ps1_gold["location_template"], "has_utf8_bom": True, "quote_char": '"'},
            actual=ps1,
        )
    if cfgs["es_de_settings_xml"].get("present"):
        es = cfgs["es_de_settings_xml"]
        es_gold = cfg_gold["es_de_settings_xml"]
        res.check(
            es["location_template"] == es_gold["location_template"]
            and es["has_single_root_element"] is False
            and es["et_fromstring_directly_succeeds"] is False
            and es["has_rom_directory_string_tag"] is True,
            category="es_de",
            surface="es_settings.xml",
            field_name="rootless_xml_and_appdata_location",
            expected={"location": es_gold["location_template"], "has_single_root_element": False},
            actual=es,
        )
    acse = cfgs["armoury_crate_se"]
    res.check(
        acse["uwp_package_present"] is True
        and set(cfg_gold["armoury_crate_se"]["uwp_localstate_subdirs"]).issubset(set(acse["uwp_localstate_subdirs"]))
        and {"Config", "UserProfile"}.issubset(set(acse["uwp_profile_children"].get("ConsoleGameProfile", [])))
        and {"Presets", "Profiles", "Templates"}.issubset(set(acse["uwp_profile_children"].get("GamePadCustomize", []))),
        category="armoury_crate_se",
        surface="UWP_Packages_LocalState_Skeleton",
        field_name="localstate_and_controller_profile_subdirs",
        expected="UWP B9ECED6F.ArmouryCrateSE_* with ConsoleGameProfile/{Config,UserProfile} & GamePadCustomize/{Presets,Profiles,Templates}",
        actual=acse,
    )

    # Multi-method CLI checks (`powercfg`, `sc.exe`, `netsh`, `tasklist`, `where.exe`, `robocopy`, `winget`, `py`, `ludusavi`)
    clis = py_data["clis"]
    pcfg_gold = ps_gold["powercfg"]

    plist_lines = [ln.rstrip("\r\n") for ln in (clis["powercfg_list"].get("stdout_all") or "").splitlines() if ln.strip()]
    res.check(
        clis["powercfg_list"].get("returncode") == 0
        and len(plist_lines) >= 3
        and plist_lines[0] == pcfg_gold["list"]["header_lines"][0]
        and all(re.match(pcfg_gold["list"]["scheme_line_regex"], ln) for ln in plist_lines[2:]),
        category="cli_powercfg",
        surface="powercfg /list",
        field_name="line_patterns",
        expected=pcfg_gold["list"]["header_lines"],
        actual=plist_lines[:3],
    )
    res.check(
        clis["powercfg_getactivescheme"].get("returncode") == 0
        and bool(re.match(pcfg_gold["list"]["scheme_line_regex"], clis["powercfg_getactivescheme"].get("stdout_first_line", ""))),
        category="cli_powercfg",
        surface="powercfg /getactivescheme",
        field_name="format",
        expected=pcfg_gold["list"]["scheme_line_regex"],
        actual=clis["powercfg_getactivescheme"].get("stdout_first_line"),
    )
    pquery_lines = [ln.rstrip("\r\n") for ln in (clis["powercfg_query_pbutton"].get("stdout_all") or "").splitlines() if ln.strip()]
    res.check(
        clis["powercfg_query_pbutton"].get("returncode") == 0
        and len(pquery_lines) == pcfg_gold["query_pbuttonaction"]["query_non_hidden_line_count"],
        category="cli_powercfg",
        surface="powercfg /query SUB_BUTTONS PBUTTONACTION",
        field_name="modern_standby_hidden_1_line",
        expected=pcfg_gold["query_pbuttonaction"]["query_non_hidden_line_count"],
        actual=len(pquery_lines),
    )
    pqh_lines = [ln.rstrip("\r\n") for ln in (clis["powercfg_qh_pbutton"].get("stdout_all") or "").splitlines() if ln.strip()]
    res.check(
        clis["powercfg_qh_pbutton"].get("returncode") == 0
        and len(pqh_lines) >= 15
        and any(re.match(pcfg_gold["query_pbuttonaction"]["qh_ac_index_line_regex"], ln) for ln in pqh_lines)
        and any(re.match(pcfg_gold["query_pbuttonaction"]["qh_dc_index_line_regex"], ln) for ln in pqh_lines),
        category="cli_powercfg",
        surface="powercfg /qh SUB_BUTTONS PBUTTONACTION",
        field_name="qh_17_lines_with_ac_dc_hex",
        expected="rc=0, >=15 lines incl. Possible Setting Index & Current AC/DC Power Setting Index: 0x...",
        actual=(len(pqh_lines), pqh_lines[-2:] if pqh_lines else []),
    )
    pa_text = clis["powercfg_a"].get("stdout_all") or ""
    res.check(
        clis["powercfg_a"].get("returncode") == 0
        and "Standby (S0 Low Power Idle)" in pa_text
        and "Hibernate" in pa_text,
        category="cli_powercfg",
        surface="powercfg /a",
        field_name="modern_standby_s0_and_hibernate",
        expected="Standby (S0 Low Power Idle) + Hibernate",
        actual=pa_text[:160],
    )

    prtc_lines = [
        ln.rstrip("\r\n")
        for ln in (clis["powercfg_qh_rtcwake"].get("stdout_all") or "").splitlines()
        if ln.strip()
    ]
    res.check(
        clis["powercfg_qh_rtcwake"].get("returncode") == 0
        and any("Current AC Power Setting Index: 0x" in ln for ln in prtc_lines)
        and any("Current DC Power Setting Index: 0x" in ln for ln in prtc_lines),
        category="cli_powercfg",
        surface="powercfg /qh SUB_SLEEP RTCWAKE",
        field_name="rtcwake_ac_dc_hex_indices",
        expected="rc=0 with Current AC/DC Power Setting Index: 0x...",
        actual=(clis["powercfg_qh_rtcwake"].get("returncode"), prtc_lines[-2:] if prtc_lines else []),
    )

    bxml_res = clis.get("powercfg_batteryreport_xml") or {}
    res.check(
        bxml_res.get("returncode") == 0
        and bool(bxml_res.get("has_batteries_tag"))
        and bool(bxml_res.get("design_gt_zero"))
        and bool(bxml_res.get("full_gt_zero")),
        category="cli_powercfg",
        surface="powercfg /batteryreport /xml",
        field_name="batteries_design_and_full_charge_capacity",
        expected="rc=0, <Batteries><Battery> with DesignCapacity > 0 and FullChargeCapacity > 0",
        actual=bxml_res,
    )

    wt_out = (clis["powercfg_waketimers"].get("stdout_all") or "").strip()
    res.check(
        clis["powercfg_waketimers"].get("returncode") == 0 and len(wt_out) > 0,
        category="cli_powercfg",
        surface="powercfg /waketimers",
        field_name="exit_0_nonempty_output",
        expected="rc=0, non-empty wake timer summary",
        actual=(clis["powercfg_waketimers"].get("returncode"), wt_out[:120]),
    )

    lw_out = (clis["powercfg_lastwake"].get("stdout_all") or "").strip()
    res.check(
        clis["powercfg_lastwake"].get("returncode") == 0 and "wake history count" in lw_out.lower(),
        category="cli_powercfg",
        surface="powercfg /lastwake",
        field_name="wake_history_count_line",
        expected="rc=0 with 'Wake History Count'",
        actual=(clis["powercfg_lastwake"].get("returncode"), lw_out[:120]),
    )

    req_out = (clis["powercfg_requests"].get("stdout_all") or "").upper()
    res.check(
        clis["powercfg_requests"].get("returncode") == 0
        and "DISPLAY:" in req_out
        and "SYSTEM:" in req_out,
        category="cli_powercfg",
        surface="powercfg /requests",
        field_name="display_and_system_sections",
        expected="rc=0 with DISPLAY: and SYSTEM: sections",
        actual=(clis["powercfg_requests"].get("returncode"), req_out[:120]),
    )

    rescue_ps_res = transport.run_powershell(_LIST_USER_PROCESSES_PS, timeout=20)
    rescue_rows: Any = None
    with_valid_rescue_json = False
    if rescue_ps_res.ok and rescue_ps_res.stdout.strip():
        try:
            parsed_rescue = json.loads(rescue_ps_res.stdout.strip())
            rescue_rows = parsed_rescue if isinstance(parsed_rescue, list) else [parsed_rescue]
            with_valid_rescue_json = all(
                isinstance(r, dict)
                and int(r.get("pid", 0)) > 4
                and int(r.get("session_id", 0)) > 0
                and isinstance(r.get("responding"), bool)
                and isinstance(r.get("process_name"), str)
                for r in rescue_rows
            ) and all(
                str(r.get("process_name") or "").lower() not in ("system", "sshd")
                for r in rescue_rows
            )
        except (ValueError, TypeError):
            with_valid_rescue_json = False
    res.check(
        rescue_ps_res.ok and with_valid_rescue_json and bool(rescue_rows),
        category="powershell_rescue",
        surface="rescue._LIST_USER_PROCESSES_PS",
        field_name="session1_user_process_projection",
        expected="rc=0, non-empty JSON list of SessionId > 0, PID > 4 processes excluding Session 0 sshd/System",
        actual=(rescue_ps_res.returncode, rescue_rows if rescue_rows is not None else rescue_ps_res.stderr[:120]),
    )

    # sc.exe query sshd & missing service
    sc_out = clis["sc_query_sshd"].get("stdout_all") or ""
    res.check(
        clis["sc_query_sshd"].get("returncode") == 0 and "SERVICE_NAME: sshd" in sc_out and "4  RUNNING" in sc_out,
        category="cli_service",
        surface="sc.exe query sshd",
        field_name="running_format",
        expected="rc=0, SERVICE_NAME: sshd, STATE : 4  RUNNING",
        actual=(clis["sc_query_sshd"].get("returncode"), sc_out[:140]),
    )
    res.check(
        clis["sc_query_missing"].get("returncode") == 1060 and "1060" in (clis["sc_query_missing"].get("stdout_first_line") or ""),
        category="cli_service",
        surface="sc.exe query <missing>",
        field_name="exit_1060",
        expected="rc=1060, FAILED 1060",
        actual=clis["sc_query_missing"],
    )

    # netsh advfirewall: `name=OpenSSH-Server-In-TCP` (InstanceID -> rc=1) vs `name=OpenSSH SSH Server (sshd)` (DisplayName -> rc=0)
    res.check(
        clis["netsh_by_id_name"].get("returncode") == 1
        and "No rules match" in (clis["netsh_by_id_name"].get("stdout_first_line") or ""),
        category="cli_firewall",
        surface="netsh show rule name=OpenSSH-Server-In-TCP",
        field_name="netsh_matches_displayname_not_instanceid",
        expected="rc=1, 'No rules match the specified criteria.'",
        actual=clis["netsh_by_id_name"],
    )
    ns_disp = clis["netsh_by_display_name"].get("stdout_all") or ""
    res.check(
        clis["netsh_by_display_name"].get("returncode") == 0
        and "OpenSSH SSH Server (sshd)" in ns_disp
        and "Private" in ns_disp
        and "Allow" in ns_disp,
        category="cli_firewall",
        surface="netsh show rule name='OpenSSH SSH Server (sshd)'",
        field_name="verbose_rule_output",
        expected="rc=0 with Rule Name, Profiles: Private, Action: Allow",
        actual=(clis["netsh_by_display_name"].get("returncode"), ns_disp[:160]),
    )

    # tasklist /FO CSV /NH
    tl_sshd = (clis["tasklist_sshd"].get("stdout_first_line") or "").strip()
    tl_exp = (clis["tasklist_explorer"].get("stdout_first_line") or "").strip()
    res.check(
        clis["tasklist_sshd"].get("returncode") == 0
        and bool(re.match(r'^"sshd\.exe","\d+","Services","0","[0-9,]+ K"$', tl_sshd))
        and clis["tasklist_explorer"].get("returncode") == 0
        and bool(re.match(r'^"explorer\.exe","\d+","Console","1","[0-9,]+ K"$', tl_exp)),
        category="cli_process",
        surface="tasklist /FO CSV /NH",
        field_name="session0_services_vs_session1_console_csv",
        expected='"sshd.exe","<PID>","Services","0","<MEM> K" & "explorer.exe","<PID>","Console","1","<MEM> K"',
        actual=(tl_sshd, tl_exp),
    )
    res.check(
        clis["tasklist_missing"].get("returncode") == 0
        and "INFO: No tasks are running" in (clis["tasklist_missing"].get("stdout_first_line") or ""),
        category="cli_process",
        surface="tasklist <missing>",
        field_name="exit_0_info_no_tasks",
        expected="rc=0, 'INFO: No tasks are running which match the specified criteria.'",
        actual=clis["tasklist_missing"],
    )

    # where.exe python & missing
    wh_paths = clis["where_python"].get("paths_templates") or []
    res.check(
        clis["where_python"].get("returncode") == 0
        and len(wh_paths) >= 1
        and any("python" in p.lower() and "windowsapps" not in p.lower() for p in wh_paths[:1]),
        category="cli_where",
        surface="where.exe python",
        field_name="real_python_first",
        expected="rc=0, real Python executable ahead of WindowsApps stub",
        actual=wh_paths,
    )
    res.check(
        clis["where_missing"].get("returncode") == 1,
        category="cli_where",
        surface="where.exe <missing>",
        field_name="exit_1",
        expected=1,
        actual=clis["where_missing"].get("returncode"),
    )

    # robocopy, winget, py -3, ludusavi & shutil.which discovery
    core_tools = ("winget", "py", "python", "robocopy", "powercfg", "sc", "netsh", "tasklist", "where")
    res.check(
        all(bool(clis["which"].get(t)) for t in core_tools),
        category="cli_which",
        surface="shutil.which",
        field_name="core_windows_tools_on_path",
        expected={t: True for t in core_tools},
        actual={t: bool(clis["which"].get(t)) for t in core_tools},
    )
    res.check(
        clis["robocopy_empty_L"].get("returncode") == 0,
        category="cli",
        surface="robocopy /L (0 files)",
        field_name="exit_code",
        expected=0,
        actual=clis["robocopy_empty_L"].get("returncode"),
    )
    res.check(
        clis["winget_version"].get("returncode") == 0
        and bool(re.match(golden["cli_surfaces"]["winget_version"]["stdout_line_regex"], clis["winget_version"].get("stdout_first_line", ""))),
        category="cli_anticipated",
        surface="winget --version",
        field_name="exit_code_and_format",
        expected=golden["cli_surfaces"]["winget_version"]["stdout_line_regex"],
        actual=clis["winget_version"].get("stdout_first_line"),
    )
    res.check(
        clis["py_3_version"].get("returncode") == 0
        and bool(re.match(golden["cli_surfaces"]["py_3_version"]["stdout_line_regex"], clis["py_3_version"].get("stdout_first_line", ""))),
        category="cli_anticipated",
        surface="py -3 --version",
        field_name="exit_code_and_format",
        expected=golden["cli_surfaces"]["py_3_version"]["stdout_line_regex"],
        actual=clis["py_3_version"].get("stdout_first_line"),
    )
    if clis["which"].get("ludusavi"):
        res.check(
            clis["ludusavi_version"].get("returncode") == 0
            and bool(
                re.match(
                    golden["cli_surfaces"]["ludusavi_version"]["stdout_line_regex"],
                    clis["ludusavi_version"].get("stdout_first_line", ""),
                )
            ),
            category="cli_anticipated",
            surface="ludusavi --version",
            field_name="exit_code_and_format",
            expected=golden["cli_surfaces"]["ludusavi_version"]["stdout_line_regex"],
            actual=clis["ludusavi_version"].get("stdout_first_line"),
        )

    res.elapsed_seconds = time.monotonic() - t0
    return res


def _resolve_docker_binary() -> str:
    for cand in (Path("/usr/local/bin/docker"), Path("/opt/homebrew/bin/docker")):
        if cand.is_file():
            return str(cand)
    found = shutil.which("docker")
    if found:
        return found
    raise RuntimeError("Docker CLI binary was not found on PATH.")


def _ensure_sim_image(docker_bin: str, image_tag: str, sim_dir: Path | None) -> None:
    insp = subprocess.run([docker_bin, "image", "inspect", image_tag], capture_output=True, text=True, check=False)
    if insp.returncode == 0:
        return
    candidates = [
        sim_dir,
        HERE / "docker_ally_sim",
        HERE.parent / "docker_ally_sim",
    ]
    for cand in candidates:
        if cand and (cand / "Dockerfile").is_file():
            bld = subprocess.run([docker_bin, "build", "-t", image_tag, str(cand)], capture_output=True, text=True, check=False)
            if bld.returncode != 0:
                raise RuntimeError(f"docker build failed: {bld.stderr or bld.stdout}")
            return
    raise RuntimeError(f"Docker image {image_tag!r} not found and no docker_ally_sim Dockerfile directory located.")


def _generate_ephemeral_key(tmp_dir: Path) -> tuple[Path, str]:
    keygen = shutil.which("ssh-keygen") or "/usr/bin/ssh-keygen"
    priv = tmp_dir / "id_ed25519_parity"
    proc = subprocess.run(
        [keygen, "-q", "-t", "ed25519", "-N", "", "-C", "parity-verifier", "-f", str(priv)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"ssh-keygen failed: {proc.stderr}")
    os.chmod(priv, 0o600)
    return priv, (tmp_dir / "id_ed25519_parity.pub").read_text(encoding="utf-8").strip()


def run_docker_profiles_audit(
    golden: dict[str, Any],
    *,
    profiles: tuple[str, ...] = DOCKER_PROFILES,
    image_tag: str = DEFAULT_DOCKER_IMAGE,
    sim_dir: Path | None = None,
) -> list[ParityAuditResult]:
    docker_bin = _resolve_docker_binary()
    _ensure_sim_image(docker_bin, image_tag, sim_dir)
    results: list[ParityAuditResult] = []

    with tempfile.TemporaryDirectory(prefix="ally_parity_verify_") as td:
        priv_key, pub_key = _generate_ephemeral_key(Path(td))
        for profile in profiles:
            cid = ""
            cname = f"ally-parity-{profile}-{os.getpid()}-{int(time.time() * 1000) % 100000}"
            hostname = f"ALLY-PARITY-{profile.upper().replace('_', '-')}"
            try:
                run_p = subprocess.run(
                    [
                        docker_bin,
                        "run",
                        "-d",
                        "-p",
                        "127.0.0.1::22",
                        "--hostname",
                        hostname,
                        "--name",
                        cname,
                        "-e",
                        f"ALLY_SIM_PROFILE={profile}",
                        "-e",
                        f"AUTHORIZED_PUBLIC_KEY={pub_key}",
                        image_tag,
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                cid = run_p.stdout.strip()
                port_p = subprocess.run([docker_bin, "port", cid, "22/tcp"], capture_output=True, text=True, check=True)
                host_port = int(port_p.stdout.strip().splitlines()[0].rsplit(":", 1)[1])

                clear_resolved_python_cache()
                transport = SshTransport(host="127.0.0.1", ssh_user="player", ssh_key=str(priv_key), port=host_port)
                deadline = time.monotonic() + 15.0
                ready = False
                while time.monotonic() < deadline:
                    pr = transport.probe(timeout=3)
                    if pr.get("ok") and pr.get("hostname") == hostname:
                        ready = True
                        break
                    time.sleep(0.2)
                if not ready:
                    raise RuntimeError(f"Docker container {profile} did not become SSH-ready within 15s")

                results.append(audit_transport_parity(transport, golden, target_name=f"docker:{profile}"))
            finally:
                if cid:
                    subprocess.run([docker_bin, "rm", "-f", cid], capture_output=True, check=False)
    return results


def format_human_report(results: list[ParityAuditResult]) -> str:
    lines: list[str] = []
    for r in results:
        status = "PASS" if r.ok else "DIVERGENCE DETECTED"
        lines.append(
            f"=== [{status}] {r.target_name} ({r.passed_checks} passed, "
            f"{len(r.divergences)} divergence(s), {r.elapsed_seconds:.2f}s) ==="
        )
        for idx, d in enumerate(r.divergences, 1):
            lines.append(f"  {idx:02d}. [{d.category}] {d.surface} :: {d.field}")
            lines.append(f"      Expected (Real ROG-ALLY): {d.expected}")
            lines.append(f"      Actual   ({r.target_name}): {d.actual}")
            if d.note:
                lines.append(f"      Note: {d.note}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="Verify Dockerized ROG Ally appliance schema parity against golden_ally_schema.json")
    ap.add_argument("--golden-schema", type=Path, default=None, help="Path to golden_ally_schema.json")
    ap.add_argument("--profiles", nargs="*", default=list(DOCKER_PROFILES), help="Docker profiles to audit")
    ap.add_argument("--image", default=DEFAULT_DOCKER_IMAGE, help="Docker simulator image tag")
    ap.add_argument("--sim-dir", type=Path, default=None, help="Optional path to docker_ally_sim build context")
    ap.add_argument("--include-live-ally", action="store_true", help="Also run read-only parity audit against live SSH host")
    ap.add_argument("--live-host", default="ally", help="SSH host alias when --include-live-ally is set")
    ap.add_argument("--json-out", type=Path, default=None, help="Write structured JSON parity report to file")
    ap.add_argument("--report-only", action="store_true", help="Exit 0 even when divergences are reported")
    args = ap.parse_args()

    golden = load_golden_schema(args.golden_schema)
    all_results: list[ParityAuditResult] = []
    if args.profiles:
        all_results.extend(
            run_docker_profiles_audit(
                golden,
                profiles=tuple(args.profiles),
                image_tag=args.image,
                sim_dir=args.sim_dir,
            )
        )
    if args.include_live_ally:
        clear_resolved_python_cache()
        live_transport = SshTransport(host=args.live_host)
        all_results.append(
            audit_transport_parity(
                live_transport,
                golden,
                target_name=f"live:{args.live_host}",
                is_live_windows=True,
            )
        )

    report_text = format_human_report(all_results)
    print(report_text)

    summary_payload = {
        "all_ok": all(r.ok for r in all_results),
        "targets_audited": len(all_results),
        "total_passed_checks": sum(r.passed_checks for r in all_results),
        "total_divergences": sum(len(r.divergences) for r in all_results),
        "results": [r.to_dict() for r in all_results],
    }
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(summary_payload, indent=2) + "\n", encoding="utf-8")

    if args.report_only:
        return 0
    return 0 if summary_payload["all_ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
