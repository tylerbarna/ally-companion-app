#!/usr/bin/python3 -S
"""Deterministic Windows PowerShell 5.1 CLI emulator backed by /sim_state/state.json and /sim_drives."""

from __future__ import annotations

import base64
import fnmatch
import json
import os
import re
import shutil
import subprocess
import sys
from typing import Any

for _sim_cand in (
    os.environ.get("ALLY_SIM_LIB_DIR", ""),
    "/usr/local/lib/ally_sim",
    os.path.dirname(os.path.abspath(__file__)),
):
    if _sim_cand and os.path.isdir(_sim_cand) and _sim_cand not in sys.path:
        sys.path.insert(0, _sim_cand)

from sim_common import (
    DRIVES_ROOT,
    decode_reg_entry_for_ps,
    load_state,
    parse_registry_path,
    reg_get_node,
    reg_get_value,
    reg_set_value,
    update_state,
    win_to_sim_path,
)

_STORAGE_MEDIATYPE_ENUM = {"unspecified": 0, "hdd": 3, "ssd": 4, "scm": 5}
_STORAGE_BUSTYPE_ENUM = {"unknown": 0, "scsi": 1, "usb": 7, "sata": 11, "sd": 12, "mmc": 13, "nvme": 17}
_STORAGE_PARTSTYLE_ENUM = {"raw": 0, "mbr": 1, "gpt": 2}
_STORAGE_HEALTH_ENUM = {"healthy": 0, "warning": 1, "unhealthy": 2, "unknown": 5}
_SVC_STATUS_ENUM = {"stopped": 1, "startpending": 2, "stoppending": 3, "running": 4}
_SVC_STARTTYPE_ENUM = {"boot": 0, "system": 1, "automatic": 2, "manual": 3, "disabled": 4}
_FW_DIRECTION_ENUM = {"inbound": 1, "in": 1, "outbound": 2, "out": 2}
_FW_ACTION_ENUM = {"allow": 2, "block": 4}
_FW_PROFILE_ENUM = {"any": 0, "domain": 1, "private": 2, "public": 4}
_NET_CATEGORY_ENUM = {"public": 0, "private": 1, "domainauthenticated": 2}
_NET_CONN_ENUM = {"disconnected": 0, "notraffic": 1, "subnet": 2, "localnetwork": 3, "internet": 4}


def _decode_encoded_command(raw_b64: str) -> str:
    cleaned = "".join((raw_b64 or "").split())
    remainder = len(cleaned) % 4
    if remainder:
        cleaned += "=" * (4 - remainder)
    decoded = base64.b64decode(cleaned).decode("utf-16-le", errors="replace")
    return decoded.lstrip("\ufeff")


def _extract_ps_script(argv: list[str]) -> str:
    idx = 0
    while idx < len(argv):
        tok = argv[idx]
        low = tok.lower()
        if low in ("-noprofile", "-nop", "-noninteractive", "-noni", "-nologo", "-nol", "-sta", "-mta"):
            idx += 1
            continue
        if low in ("-executionpolicy", "-ep", "-ex", "-windowstyle", "-w", "-inputformat", "-outputformat"):
            idx += 2
            continue
        if low in ("-encodedcommand", "-enc", "-ec", "-e") and idx + 1 < len(argv):
            decoded = _decode_encoded_command(argv[idx + 1])
            if "[Console]::In.ReadToEnd()" in decoded:
                stdin_b64 = sys.stdin.read().strip()
                return base64.b64decode(stdin_b64).decode("utf-8", errors="replace") if stdin_b64 else ""
            return decoded
        if low in ("-file", "-f") and idx + 1 < len(argv):
            fpath = win_to_sim_path(argv[idx + 1])
            with open(fpath, encoding="utf-8", errors="replace") as fh:
                return fh.read()
        if low in ("-command", "-c"):
            rest = argv[idx + 1 :]
            if not rest or rest == ["-"]:
                return sys.stdin.read()
            return " ".join(rest)
        if tok == "-":
            return sys.stdin.read()
        return " ".join(argv[idx:])
    if not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


def _parse_flag_arg(cmd_text: str, flag_name: str, env_vars: dict[str, Any] | None = None) -> str:
    pat = rf"-{flag_name}(?:\s+|:)(?:'([^']*)'|\"([^\"]*)\"|([^\s|;]+))"
    m = re.search(pat, cmd_text, flags=re.IGNORECASE)
    if not m:
        return ""
    raw = (m.group(1) or m.group(2) or m.group(3) or "").strip()
    if env_vars and raw.startswith("$") and re.fullmatch(r"\$[A-Za-z0-9_]+", raw):
        resolved = env_vars.get(raw[1:])
        if resolved is not None:
            return str(resolved).strip()
    return raw


def _parse_list_flag_arg(cmd_text: str, flag_name: str) -> list[str]:
    pat = rf"-{flag_name}(?:\s+|:)(?:'([^']*)'|\"([^\"]*)\"|([^\s|;,]+(?:\s*,\s*[^\s|;,]+)*))"
    m = re.search(pat, cmd_text, flags=re.IGNORECASE)
    if not m:
        return []
    raw = (m.group(1) or m.group(2) or m.group(3) or "").strip()
    return [tok.strip().strip("'\"") for tok in raw.split(",") if tok.strip().strip("'\"")]


def _expand_inline_ps_expr(text: str, env_vars: dict[str, Any]) -> str:
    if not env_vars or "$" not in text:
        return text

    def _replace_concat(match: re.Match[str]) -> str:
        var_name = match.group(1)
        lit_suffix = match.group(2) if match.group(2) is not None else (match.group(3) or "")
        val = env_vars.get(var_name, "")
        return f"'{val}{lit_suffix}'"

    expanded = re.sub(
        r"\(\s*\$([A-Za-z0-9_]+)\s*\+\s*(?:'([^']*)'|\"([^\"]*)\")\s*\)",
        _replace_concat,
        text,
    )
    return expanded


def _eval_wql_atom(obj: dict[str, Any], atom: str) -> bool:
    a = atom.strip()
    while a.startswith("(") and a.endswith(")"):
        a = a[1:-1].strip()
    m_like = re.match(r"^([A-Za-z0-9_]+)\s+LIKE\s+['\"]([^'\"]*)['\"]$", a, flags=re.IGNORECASE)
    if m_like:
        prop = m_like.group(1).lower()
        pat_sql = m_like.group(2).lower()
        val = next((v for k, v in obj.items() if k.lower() == prop), None)
        if val is None:
            return False
        fn_pat = pat_sql.replace("%", "*").replace("_", "?")
        return fnmatch.fnmatchcase(str(val).lower(), fn_pat)

    m_eq = re.match(r"^([A-Za-z0-9_]+)\s*=\s*(?:'([^']*)'|\"([^\"]*)\"|([^\s)]+))$", a, flags=re.IGNORECASE)
    if m_eq:
        prop = m_eq.group(1).lower()
        rhs = (
            m_eq.group(2)
            if m_eq.group(2) is not None
            else (m_eq.group(3) if m_eq.group(3) is not None else (m_eq.group(4) or ""))
        )
        val = next((v for k, v in obj.items() if k.lower() == prop), None)
        if val is None:
            return rhs.lower() == "null"
        if isinstance(val, bool):
            return ("true" if val else "false") == rhs.lower() or ("1" if val else "0") == rhs
        if isinstance(val, int):
            try:
                return val == int(rhs)
            except ValueError:
                return str(val).lower() == rhs.lower()
        return str(val).lower() == rhs.lower()
    return True


def _apply_wql_filter(items: list[dict[str, Any]], wql: str) -> list[dict[str, Any]]:
    if not wql.strip():
        return items
    or_clauses = re.split(r"\s+OR\s+", wql.strip(), flags=re.IGNORECASE)
    matched: list[dict[str, Any]] = []
    for obj in items:
        for clause in or_clauses:
            and_atoms = re.split(r"\s+AND\s+", clause.strip(), flags=re.IGNORECASE)
            if all(_eval_wql_atom(obj, atom) for atom in and_atoms):
                matched.append(obj)
                break
    return matched


def _build_volumes_cdxml(st: dict[str, Any], drive_filter: str = "") -> list[dict[str, Any]]:
    vols = st.get("volumes") or {}
    dtype_labels = {2: "Removable", 3: "Fixed"}
    out: list[dict[str, Any]] = []
    filt = drive_filter.strip().rstrip(":\\/").upper()
    for letter in sorted(vols):
        if filt and letter.upper() != filt:
            continue
        v = vols[letter]
        out.append({
            "DriveLetter": letter.upper(),
            "FileSystem": str(v.get("fs") or "NTFS"),
            "FileSystemLabel": str(v.get("label") or ""),
            "DriveType": dtype_labels.get(int(v.get("drive_type") or 3), "Fixed"),
            "HealthStatus": str(v.get("health_status") or "Healthy"),
            "OperationalStatus": "OK",
            "SizeRemaining": int(v.get("free_bytes") or 0),
            "Size": int(v.get("total_bytes") or 0),
        })
    return out


def _project_service_ps51(rec: dict[str, Any]) -> dict[str, Any]:
    st_raw = rec.get("Status")
    st_int = st_raw if isinstance(st_raw, int) else _SVC_STATUS_ENUM.get(str(st_raw or "Stopped").lower(), 1)
    stype_raw = rec.get("StartType")
    stype_int = (
        stype_raw if isinstance(stype_raw, int) else _SVC_STARTTYPE_ENUM.get(str(stype_raw or "Manual").lower(), 3)
    )
    return {
        "Name": str(rec.get("Name") or ""),
        "DisplayName": str(rec.get("DisplayName") or rec.get("Name") or ""),
        "Status": int(st_int),
        "StartType": int(stype_int),
    }


def _project_firewall_ps51(rec: dict[str, Any]) -> dict[str, Any]:
    en_raw = rec.get("Enabled", True)
    en_int = 1 if (en_raw is True or str(en_raw).lower() in ("1", "true", "yes")) else 2
    dir_raw = rec.get("Direction", "Inbound")
    dir_int = dir_raw if isinstance(dir_raw, int) else _FW_DIRECTION_ENUM.get(str(dir_raw).lower(), 1)
    act_raw = rec.get("Action", "Allow")
    act_int = act_raw if isinstance(act_raw, int) else _FW_ACTION_ENUM.get(str(act_raw).lower(), 2)
    prof_raw = rec.get("Profile", "Private")
    prof_int = prof_raw if isinstance(prof_raw, int) else _FW_PROFILE_ENUM.get(str(prof_raw).lower(), 2)
    inst_id = str(rec.get("InstanceID") or rec.get("Name") or "OpenSSH-Server-In-TCP")
    return {
        "Name": inst_id,
        "InstanceID": inst_id,
        "DisplayName": str(rec.get("DisplayName") or inst_id),
        "Enabled": int(en_int),
        "Direction": int(dir_int),
        "Action": int(act_int),
        "Profile": int(prof_int),
        "Profiles": int(prof_int),
    }


def _project_conn_profile_ps51(rec: dict[str, Any]) -> dict[str, Any]:
    cat = rec.get("NetworkCategory", 1)
    cat_int = cat if isinstance(cat, int) else _NET_CATEGORY_ENUM.get(str(cat).lower(), 1)
    v4 = rec.get("IPv4Connectivity", 4)
    v4_int = v4 if isinstance(v4, int) else _NET_CONN_ENUM.get(str(v4).lower(), 4)
    v6 = rec.get("IPv6Connectivity", 1)
    v6_int = v6 if isinstance(v6, int) else _NET_CONN_ENUM.get(str(v6).lower(), 1)
    return {
        "Name": str(rec.get("Name") or ""),
        "InterfaceAlias": str(rec.get("InterfaceAlias") or "Wi-Fi 2"),
        "NetworkCategory": int(cat_int),
        "IPv4Connectivity": int(v4_int),
        "IPv6Connectivity": int(v6_int),
    }


def _get_process_table(st: dict[str, Any]) -> list[dict[str, Any]]:
    details = st.get("process_details")
    if isinstance(details, list) and details:
        return list(details)
    rows: list[dict[str, Any]] = []
    for idx, p in enumerate(st.get("processes") or []):
        pname = str(p)
        low = pname.lower()
        is_sys = low == "system"
        is_s0 = low in ("system", "sshd", "svchost")
        rows.append({
            "name": pname,
            "image": "System" if is_sys else (pname if low.endswith(".exe") else f"{pname}.exe"),
            "pid": 4 if is_sys else (1000 + idx * 4),
            "session_name": "Services" if is_s0 else "Console",
            "session_id": 0 if is_s0 else 1,
            "path": None if is_sys else f"C:\\Windows\\System32\\{pname}.exe",
        })
    return rows


def _build_cim_objects(class_name: str, namespace: str, is_wmi_dcom: bool, st: dict[str, Any]) -> list[dict[str, Any]]:
    cls_low = class_name.strip().lower()
    ns_low = (namespace or "root/cimv2").strip().replace("\\", "/").lower()
    hw = st.get("hardware") or {}
    os_meta = st.get("os") or {}
    batt = st.get("battery") or {}
    uname = str(st.get("username") or "player")
    hname = str(st.get("hostname") or "ROG-ALLY-SIM")

    # Namespace: root/wmi (ACPI Battery classes: MI vs DCOM quirk)
    if ns_low == "root/wmi" or cls_low in ("batterystaticdata", "batteryfullchargedcapacity", "batterystatus"):
        tag = int(batt.get("tag", 4))
        if cls_low == "batterystaticdata":
            if not is_wmi_dcom:
                return []
            return [{
                "DesignedCapacity": int(batt.get("design_capacity", 80000)),
                "Tag": tag,
                "Chemistry": int(batt.get("chemistry", 1852787020)),
                "CriticalBias": 0,
            }]
        if cls_low == "batteryfullchargedcapacity":
            return [{
                "FullChargedCapacity": int(batt.get("full_charge_capacity", 69920)),
                "Tag": tag,
            }]
        if cls_low == "batterystatus":
            on_ac = bool(batt.get("on_ac", True))
            return [{
                "Active": True,
                "Charging": False,
                "Critical": False,
                "Discharging": not on_ac,
                "PowerOnline": on_ac,
                "RemainingCapacity": int(batt.get("remaining_capacity", 65725)),
                "Tag": tag,
                "Voltage": int(batt.get("voltage", 16800)),
                "ChargeRate": int(batt.get("charge_rate", 0)),
                "DischargeRate": int(batt.get("discharge_rate", 0)),
            }]

    # Namespace: root/Microsoft/Windows/Storage
    if "windows/storage" in ns_low or cls_low.startswith("msft_"):
        if cls_low == "msft_physicaldisk":
            out = []
            for d in st.get("disks") or []:
                mt = _STORAGE_MEDIATYPE_ENUM.get(str(d.get("MediaType") or "Unspecified").lower(), 0)
                bt = _STORAGE_BUSTYPE_ENUM.get(str(d.get("BusType") or "Unknown").lower(), 0)
                hs = _STORAGE_HEALTH_ENUM.get(str(d.get("HealthStatus") or "Healthy").lower(), 0)
                out.append({
                    "DeviceId": str(d.get("DeviceId", d.get("Number", 0))),
                    "FriendlyName": str(d.get("FriendlyName") or "Disk"),
                    "MediaType": mt,
                    "BusType": bt,
                    "HealthStatus": hs,
                    "OperationalStatus": [2],
                    "Size": int(d.get("Size") or 0),
                })
            return out
        if cls_low == "msft_volume":
            out = []
            vols = st.get("volumes") or {}
            for letter in sorted(vols):
                v = vols[letter]
                hs = _STORAGE_HEALTH_ENUM.get(str(v.get("health_status") or "Healthy").lower(), 0)
                out.append({
                    "DriveLetter": letter.upper(),
                    "FileSystem": str(v.get("fs") or "NTFS"),
                    "FileSystemLabel": str(v.get("label") or ""),
                    "DriveType": int(v.get("drive_type") or 3),
                    "HealthStatus": hs,
                    "OperationalStatus": [2],
                    "SizeRemaining": int(v.get("free_bytes") or 0),
                    "Size": int(v.get("total_bytes") or 0),
                })
            return out
        if cls_low == "msft_partition":
            out = []
            for p in st.get("partitions") or []:
                out.append({
                    "DiskNumber": int(p.get("DiskNumber", 0)),
                    "PartitionNumber": int(p.get("PartitionNumber", 1)),
                    "DriveLetter": p.get("DriveLetter"),
                    "Size": int(p.get("Size") or 0),
                    "Type": None,
                    "GptType": p.get("GptType"),
                    "IsBoot": bool(p.get("IsBoot", False)),
                    "IsSystem": bool(p.get("IsSystem", False)),
                    "IsOffline": bool(p.get("IsOffline", False)),
                    "IsReadOnly": bool(p.get("IsReadOnly", False)),
                })
            return out
        if cls_low == "msft_disk":
            out = []
            for d in st.get("disks") or []:
                bt = _STORAGE_BUSTYPE_ENUM.get(str(d.get("BusType") or "Unknown").lower(), 0)
                ps = _STORAGE_PARTSTYLE_ENUM.get(str(d.get("PartitionStyle") or "GPT").lower(), 2)
                hs = _STORAGE_HEALTH_ENUM.get(str(d.get("HealthStatus") or "Healthy").lower(), 0)
                out.append({
                    "Number": int(d.get("Number", 0)),
                    "FriendlyName": str(d.get("FriendlyName") or "Disk"),
                    "BusType": bt,
                    "PartitionStyle": ps,
                    "HealthStatus": hs,
                    "OperationalStatus": [2],
                    "Size": int(d.get("Size") or 0),
                    "IsBoot": bool(d.get("IsBoot", False)),
                    "IsSystem": bool(d.get("IsSystem", False)),
                    "IsReadOnly": bool(d.get("IsReadOnly", False)),
                })
            return out
        if cls_low == "msft_storagereliabilitycounter":
            return []
        if cls_low == "msft_mpcomputerstatus":
            return [dict(st.get("defender") or {})]
        if cls_low == "msft_netfirewallrule":
            out = []
            for r in st.get("firewall_rules") or []:
                proj = _project_firewall_ps51(r)
                out.append({
                    "InstanceID": proj["InstanceID"],
                    "Name": None,
                    "DisplayName": proj["DisplayName"],
                    "Enabled": proj["Enabled"],
                    "Direction": proj["Direction"],
                    "Action": proj["Action"],
                    "Profiles": proj["Profiles"],
                })
            return out
        if cls_low == "msft_netaddressfilter":
            out = []
            for r in st.get("firewall_rules") or []:
                inst_id = str(r.get("InstanceID") or r.get("Name") or "OpenSSH-Server-In-TCP")
                out.append({
                    "InstanceID": inst_id,
                    "LocalAddress": "Any",
                    "RemoteAddress": list(r.get("RemoteAddress") or ["Any"]),
                })
            return out
        if cls_low == "msft_netconnectionprofile":
            return [_project_conn_profile_ps51(c) for c in (st.get("connection_profiles") or [])]

    # Namespace: root/cimv2 (Win32_* classes)
    if cls_low == "win32_computersystem":
        return [{
            "Manufacturer": hw.get("manufacturer", "ASUSTeK COMPUTER INC."),
            "Model": hw.get("model", "ROG Ally X RC72LA_RC72LA"),
            "SystemFamily": hw.get("system_family", "ROG Ally"),
            "TotalPhysicalMemory": int(hw.get("total_ram_bytes", 24 * (1024**3))),
            "Name": hname,
            "Domain": "WORKGROUP",
            "UserName": f"{hname}\\{uname}",
        }]
    if cls_low == "win32_baseboard":
        default_board = "RC71L" if "rc71l" in str(hw.get("model") or "").lower() else "RC72LA"
        return [{
            "Manufacturer": hw.get("baseboard_manufacturer", hw.get("manufacturer", "ASUSTeK COMPUTER INC.")),
            "Product": hw.get("baseboard_product", default_board),
            "Version": hw.get("baseboard_version", "1.0"),
            "SerialNumber": hw.get("serial_number", "SIMULATED-ALLY-0001"),
        }]
    if cls_low == "win32_operatingsystem":
        ram_kb = int(hw.get("total_ram_bytes", 24 * (1024**3))) // 1024
        return [{
            "Caption": os_meta.get("caption", "Microsoft Windows 11 Home"),
            "Version": os_meta.get("version", "10.0.26200"),
            "BuildNumber": str(os_meta.get("build_number", "26200")),
            "OSArchitecture": os_meta.get("architecture", "64-bit"),
            "TotalVisibleMemorySize": ram_kb,
            "FreePhysicalMemory": int(ram_kb * 0.72),
        }]
    if cls_low == "win32_battery":
        on_ac = bool(batt.get("on_ac", True))
        return [{
            "EstimatedChargeRemaining": int(batt.get("percent", 94)),
            "BatteryStatus": 2 if on_ac else 1,
            "DesignCapacity": None,
            "FullChargeCapacity": None,
        }]
    if cls_low == "win32_bios":
        return [{
            "Manufacturer": hw.get("bios_manufacturer", "American Megatrends International, LLC."),
            "SMBIOSBIOSVersion": hw.get("bios_version", "RC72LA.313"),
            "Version": hw.get("bios_version_label", "ALASKA - 1072009"),
            "ReleaseDate": hw.get("bios_release_date_wcf", "/Date(1785715200000)/"),
            "SerialNumber": hw.get("serial_number", "SIMULATED-ALLY-0001"),
        }]
    if cls_low == "win32_videocontroller":
        vc = st.get("video_controller")
        if isinstance(vc, dict):
            return [dict(vc)]
        return [{
            "Name": hw.get("gpu_name", "AMD Radeon Graphics"),
            "DriverVersion": "32.0.32015.14001",
            "DriverDate": "/Date(1793059200000)/",
            "AdapterCompatibility": "Advanced Micro Devices, Inc.",
            "Status": "OK",
        }]
    if cls_low == "win32_pagefileusage":
        return [dict(pf) for pf in (st.get("pagefiles") or [])]
    if cls_low == "win32_networkadapter":
        adapters = st.get("network_adapters")
        if isinstance(adapters, list) and adapters:
            return [dict(a) for a in adapters]
        return [{
            "DeviceID": "1",
            "Name": "MediaTek Wi-Fi 6E MT7922 (RZ616) 160MHz Wireless LAN Card",
            "NetConnectionID": "Wi-Fi 2",
            "Manufacturer": "MediaTek, Inc.",
            "AdapterType": "Ethernet 802.3",
            "PhysicalAdapter": True,
            "NetEnabled": True,
            "Speed": 1201000000,
        }]
    if cls_low == "win32_pnpsigneddriver":
        return [dict(d) for d in (st.get("drivers") or [])]
    if cls_low == "win32_logicaldisk":
        vols = st.get("volumes") or {}
        out = []
        for letter in sorted(vols):
            v = vols[letter]
            dt = int(v.get("drive_type") or 3)
            out.append({
                "DeviceID": f"{letter.upper()}:",
                "DriveType": dt,
                "FileSystem": str(v.get("fs") or "NTFS"),
                "FreeSpace": int(v.get("free_bytes") or 0),
                "Size": int(v.get("total_bytes") or 0),
                "MediaType": 12 if dt == 3 else None,
            })
        return out
    if cls_low == "win32_diskdrive":
        parts = st.get("partitions") or []
        out = []
        for d in st.get("disks") or []:
            idx = int(d.get("Number", 0))
            bt = str(d.get("BusType") or "").upper()
            p_cnt = sum(1 for p in parts if int(p.get("DiskNumber", -1)) == idx)
            out.append({
                "Index": idx,
                "DeviceID": f"\\\\.\\PHYSICALDRIVE{idx}",
                "Model": str(d.get("FriendlyName") or "Disk"),
                "InterfaceType": "SCSI",
                "MediaType": "Fixed hard disk media" if bt == "NVMe" else "Removable Media",
                "Partitions": p_cnt,
                "Size": int(d.get("Size") or 0),
                "Status": "OK",
            })
        return out
    if cls_low == "win32_diskpartition":
        out = []
        for p in st.get("partitions") or []:
            d_idx = int(p.get("DiskNumber", 0))
            p_zero = max(0, int(p.get("PartitionNumber", 1)) - 1)
            is_sys = bool(p.get("IsSystem", False))
            is_boot = bool(p.get("IsBoot", False))
            out.append({
                "DiskIndex": d_idx,
                "Index": p_zero,
                "DeviceID": f"Disk #{d_idx}, Partition #{p_zero}",
                "Bootable": is_sys or is_boot,
                "BootPartition": is_sys,
                "PrimaryPartition": True,
                "Size": int(p.get("Size") or 0),
                "StartingOffset": int(p.get("StartingOffset", 1048576)),
                "Type": str(p.get("WmiType") or p.get("Type") or "GPT: Basic Data"),
            })
        return out
    if cls_low == "win32_service":
        start_mode_map = {2: "Auto", 3: "Manual", 4: "Disabled"}
        out = []
        for svc in (st.get("services") or {}).values():
            is_run = str(svc.get("Status") or "").lower() in ("running", "4")
            s_num = int(svc.get("Start", 2 if str(svc.get("StartType") or "").lower() == "automatic" else 3))
            out.append({
                "Name": str(svc.get("Name") or ""),
                "DisplayName": str(svc.get("DisplayName") or svc.get("Name") or ""),
                "State": "Running" if is_run else "Stopped",
                "StartMode": start_mode_map.get(s_num, "Manual"),
                "Status": "OK",
                "StartName": "LocalSystem",
                "ProcessId": int(svc.get("ProcessId", 1120 if is_run else 0)),
                "Started": is_run,
            })
        return out
    if cls_low == "win32_process":
        out = []
        for p in _get_process_table(st):
            out.append({
                "Name": str(p.get("image") or p.get("name") or ""),
                "ProcessId": int(p.get("pid", 0)),
                "SessionId": int(p.get("session_id", 0)),
                "ExecutablePath": p.get("path"),
            })
        return out
    return []


def _select_props(items: list[Any], props: list[str], expand_prop: str = "", first_n: int | None = None) -> list[Any]:
    seq = list(items)
    if first_n is not None:
        seq = seq[: max(0, first_n)]

    if expand_prop:
        target = expand_prop.lower()
        expanded = []
        for obj in seq:
            if isinstance(obj, dict):
                for k, v in obj.items():
                    if k.lower() == target:
                        expanded.append(v)
                        break
        return expanded

    if props and props != ["*"]:
        filtered_seq = []
        for obj in seq:
            if not isinstance(obj, dict):
                filtered_seq.append(obj)
                continue
            row = {}
            for p in props:
                plow = p.lower()
                for k, v in obj.items():
                    if k.lower() == plow:
                        row[p] = v
                        break
                else:
                    row[p] = None
            filtered_seq.append(row)
        return filtered_seq
    return seq


def _handle_known_ally_scripts(script: str) -> tuple[bool, int, str, str]:
    s = script.strip()

    # 1. SshTransport._PS_RESOLVE_PYTHON
    if "Test-RealPython" in s and "Get-Command py.exe" in s:
        return True, 0, "/usr/local/bin/python\n", ""

    # 2a. discovery.hardware.detect_hardware_profile
    if "Win32_ComputerSystem" in s and "Win32_OperatingSystem" in s and "total_ram_gb" in s:
        st = load_state()
        cs = _build_cim_objects("Win32_ComputerSystem", "root/cimv2", False, st)[0]
        os_obj = _build_cim_objects("Win32_OperatingSystem", "root/cimv2", False, st)[0]
        bb = _build_cim_objects("Win32_BaseBoard", "root/cimv2", False, st)[0]
        bios = _build_cim_objects("Win32_BIOS", "root/cimv2", False, st)[0]
        gpu = _build_cim_objects("Win32_VideoController", "root/cimv2", False, st)[0]
        ram_bytes = int(cs["TotalPhysicalMemory"])
        ram_gb = round(float(ram_bytes) / float(1024**3), 1)
        out = {
            "manufacturer": cs["Manufacturer"],
            "model": cs["Model"],
            "system_family": cs["SystemFamily"],
            "baseboard_product": bb["Product"],
            "bios_version": bios["SMBIOSBIOSVersion"],
            "gpu_name": gpu["Name"],
            "total_ram_bytes": ram_bytes,
            "total_ram_gb": ram_gb,
            "os_caption": os_obj["Caption"],
            "os_build": os_obj["BuildNumber"],
        }
        return True, 0, json.dumps(out, separators=(",", ":")) + "\n", ""

    # 2b. discovery.handheld_profiles.detect_handheld_profile
    if "Win32_ComputerSystem" in s and "Win32_BaseBoard" in s and "baseboard_product" in s:
        st = load_state()
        cs = _build_cim_objects("Win32_ComputerSystem", "root/cimv2", False, st)[0]
        bb = _build_cim_objects("Win32_BaseBoard", "root/cimv2", False, st)[0]
        bios = _build_cim_objects("Win32_BIOS", "root/cimv2", False, st)[0]
        gpu = _build_cim_objects("Win32_VideoController", "root/cimv2", False, st)[0]
        out_hp = {
            "manufacturer": cs["Manufacturer"],
            "model": cs["Model"],
            "system_family": cs["SystemFamily"],
            "baseboard_product": bb["Product"],
            "bios_version": bios["SMBIOSBIOSVersion"],
            "gpu_name": gpu["Name"],
            "total_ram_bytes": cs["TotalPhysicalMemory"],
        }
        return True, 0, json.dumps(out_hp, separators=(",", ":")) + "\n", ""

    # 2c. features.sd_formatter._build_sd_preflight_ps
    if "Win32_PageFileUsage" in s and "$volsOut" in s and "$targetVol" in s:
        m_let = re.search(r"\$Letter\s*=\s*'([A-Za-z])'", s)
        letter = (m_let.group(1) if m_let else "D").upper()
        st = load_state()
        is_admin = bool(st.get("is_admin", True))
        uname = str(st.get("username") or "player")
        sys_drive = str(st.get("system_drive") or "C").strip().upper() or "C"
        vols_cdxml = _build_volumes_cdxml(st)
        vols_out = [
            {
                "letter": v["DriveLetter"],
                "fs": v["FileSystem"],
                "label": v["FileSystemLabel"],
                "free_bytes": v["SizeRemaining"],
                "total_bytes": v["Size"],
                "drive_type": v["DriveType"],
                "health_status": v["HealthStatus"],
            }
            for v in vols_cdxml
        ]
        t_vol = next((v for v in vols_cdxml if v["DriveLetter"] == letter), None)
        parts = [
            p
            for p in (st.get("partitions") or [])
            if str(p.get("DriveLetter") or "").upper() == letter
        ]
        t_part = parts[0] if parts else None
        d_num = int(t_part["DiskNumber"]) if (t_part and t_part.get("DiskNumber") is not None) else None
        disks = [d for d in (st.get("disks") or []) if d_num is not None and int(d.get("Number", -1)) == d_num]
        t_disk = disks[0] if disks else None
        gpt_type = str(t_part.get("GptType") or "").lower() if t_part else ""
        is_efi = gpt_type in (
            "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}",
            "{e3c9e316-0b5c-4db8-817d-f92df00215ae}",
            "{de94bba4-06d1-4d40-a16a-bfd50179d6ac}",
        ) or os.path.exists(win_to_sim_path(f"{letter}:\\EFI\\Microsoft\\Boot"))
        has_pf = any(
            os.path.exists(win_to_sim_path(f"{letter}:\\{sf}"))
            for sf in ("pagefile.sys", "swapfile.sys", "hiberfil.sys")
        )
        has_xbox = os.path.exists(win_to_sim_path(f"{letter}:\\XboxGames")) or os.path.exists(
            win_to_sim_path(f"{letter}:\\WindowsApps")
        )
        is_os_vol = (letter == sys_drive) or os.path.exists(win_to_sim_path(f"{letter}:\\Windows\\System32"))
        proc_list = [
            {"name": str(p.get("name") or ""), "path": str(p.get("path") or "")}
            for p in _get_process_table(st)
            if str(p.get("name") or "").strip()
        ]
        payload_pre = {
            "is_admin": is_admin,
            "on_ac": bool(st.get("on_ac", True)),
            "system_drive": sys_drive,
            "user_profile": f"C:\\Users\\{uname}",
            "volumes": vols_out,
            "target": {
                "exists": t_vol is not None,
                "drive_type": str(t_vol["DriveType"]) if t_vol else "",
                "volume_serial": "1A2B3C4D" if t_vol else "",
                "fs": t_vol["FileSystem"] if t_vol else "",
                "label": t_vol["FileSystemLabel"] if t_vol else "",
                "free_bytes": t_vol["SizeRemaining"] if t_vol else 0,
                "total_bytes": t_vol["Size"] if t_vol else 0,
                "disk_number": d_num,
                "partition_number": int(t_part.get("PartitionNumber", 1)) if t_part else None,
                "gpt_type": gpt_type,
                "bus_type": str(t_disk.get("BusType") or "") if t_disk else "",
                "media_type": str(t_disk.get("MediaType") or "") if t_disk else "",
                "is_boot": bool((t_part and t_part.get("IsBoot")) or (t_disk and t_disk.get("IsBoot"))),
                "is_system": bool((t_part and t_part.get("IsSystem")) or (t_disk and t_disk.get("IsSystem"))),
                "is_offline": bool(t_part and t_part.get("IsOffline")),
                "is_readonly": bool((t_part and t_part.get("IsReadOnly")) or (t_disk and t_disk.get("IsReadOnly"))),
                "is_efi": is_efi,
                "has_pagefile": has_pf,
                "is_os_volume": is_os_vol,
                "has_xbox_dirs": has_xbox,
            },
            "processes": proc_list,
        }
        return True, 0, json.dumps(payload_pre, separators=(",", ":")) + "\n", ""

    # 3. Process list query: (Get-Process ... | Select-Object -ExpandProperty ProcessName) -join ','
    if "Get-Process" in s and "-ExpandProperty ProcessName" in s and "-join ','" in s:
        st = load_state()
        procs = [str(p.get("name") or "") for p in _get_process_table(st) if str(p.get("name") or "").strip()]
        return True, 0, ",".join(procs) + "\n", ""

    # 3b. features.battery.query_hibernate_available
    if "Get-AllyHibernateAvailable) } | ConvertTo-Json" in s:
        return True, 0, json.dumps({"hibernate_available": load_state().get("hibernate_available", True)}) + "\n", ""

    # 4. features.presets._INSPECT_PRESETS_PS
    if "preset_backup.json" in s and "all_schemes_hibernate" in s and "dc_power_button_index" in s:
        st = load_state()
        uname = str(st.get("username") or "player")
        is_admin = bool(st.get("is_admin", True))
        found_hb, hb_val = reg_get_value(
            st, "HKLM", ["SYSTEM", "CurrentControlSet", "Control", "Session Manager", "Power"], "HiberbootEnabled"
        )
        fast_enabled = (int(hb_val) == 1) if (found_hb and hb_val is not None) else False
        bak_path = win_to_sim_path(f"C:\\Users\\{uname}\\.ally-companion\\preset_backup.json")
        has_backup = os.path.isfile(bak_path)
        bak_obj: dict[str, Any] = {}
        backup_readable = True
        if has_backup:
            try:
                with open(bak_path, encoding="utf-8") as bfh:
                    loaded_bak = json.load(bfh)
                    if isinstance(loaded_bak, dict):
                        bak_obj = loaded_bak
            except (OSError, ValueError):
                bak_obj = {}
            backup_readable = bool(bak_obj)
        has_hb_bak = bak_obj.get("hiberboot") is not None
        hb_tgt = int(bak_obj["hiberboot"]) if has_hb_bak else 1
        has_wifi_bak = isinstance(bak_obj.get("wifi_pnp"), dict) and len(bak_obj["wifi_pnp"]) > 0
        restore_req_admin = bool(
            (has_hb_bak and found_hb and hb_val is not None and int(hb_val) != hb_tgt)
            or has_wifi_bak
        )

        pb = st.get("power_schemes") or {}
        schemes = pb.get("schemes") or {}
        all_hib = len(schemes) > 0
        all_rtc_off = len(schemes) > 0
        cur_dc_idx = ""
        for meta in schemes.values():
            ac_v = int(meta.get("pbutton_ac", 1))
            dc_v = int(meta.get("pbutton_dc", 1))
            if not cur_dc_idx:
                cur_dc_idx = f"0x{dc_v:08x}"
            if ac_v != 2 or dc_v != 2:
                all_hib = False
            if int(meta.get("rtcwake_dc", 2)) != 0:
                all_rtc_off = False

        out = {
            "is_admin": is_admin,
            "fast_startup_enabled": fast_enabled,
            "all_schemes_hibernate": all_hib,
            "bag_safe_wake_guard_enabled": all_rtc_off,
            "has_backup": has_backup,
            "backup_readable": backup_readable,
            "hibernate_available": st.get("hibernate_available", True),
            "restore_requires_admin": restore_req_admin,
            "scheme_count": len(schemes),
            "dc_power_button_index": cur_dc_idx,
        }
        return True, 0, json.dumps(out, separators=(",", ":")) + "\n", ""

    if "function Read-AllyPresetBackup" in s:
        st_bak = load_state()
        preset_bak = win_to_sim_path(
            f"C:\\Users\\{st_bak.get('username') or 'player'}\\.ally-companion\\preset_backup.json"
        )
        if os.path.isfile(preset_bak):
            try:
                with open(preset_bak, encoding="utf-8") as fh:
                    preset_bak_ok = isinstance(json.load(fh), dict)
            except (OSError, ValueError):
                preset_bak_ok = False
            if not preset_bak_ok:
                return True, 1, "", f"The saved preset backup {preset_bak} is unreadable.\n"

    # 5. features.presets: apply hibernate_on_power_button
    if "Power button set to Hibernate across" in s and "schemes_pbutton" in s:
        if load_state().get("hibernate_available", True) is not True:
            return True, 1, "", "Hibernate is not available. The power button was not changed.\n"

        def _apply_hib(st: dict) -> int:
            uname = str(st.get("username") or "player")
            bak_path = win_to_sim_path(
                f"C:\\Users\\{uname}\\.ally-companion\\preset_backup.json", require_mounted_drive=True
            )
            os.makedirs(os.path.dirname(bak_path), exist_ok=True)
            bak: dict[str, Any] = {}
            if os.path.isfile(bak_path):
                try:
                    with open(bak_path, encoding="utf-8") as fh:
                        bak = json.load(fh)
                except (OSError, ValueError):
                    bak = {}
            saved_schemes = bak.setdefault("schemes_pbutton", {})
            schemes = (st.setdefault("power_schemes", {})).setdefault("schemes", {})
            for guid, meta in schemes.items():
                if guid not in saved_schemes:
                    saved_schemes[guid] = {
                        "dc": int(meta.get("pbutton_dc", 1)),
                        "ac": int(meta.get("pbutton_ac", 1)),
                    }
                meta["pbutton_dc"] = 2
                meta["pbutton_ac"] = 2
            with open(bak_path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(bak, fh, indent=2)
            return len(schemes)

        cnt = update_state(_apply_hib)
        return (
            True,
            0,
            f"Power button set to Hibernate across {cnt} power plan(s) (reversible via Restore Saved Power Settings).\n",
            "",
        )

    # 5b. features.presets: apply bag_safe_wake_guard
    if "Disabled battery wake timers across" in s and "schemes_rtcwake" in s:
        def _apply_wake_guard(st: dict) -> int:
            uname = str(st.get("username") or "player")
            bak_path = win_to_sim_path(
                f"C:\\Users\\{uname}\\.ally-companion\\preset_backup.json", require_mounted_drive=True
            )
            os.makedirs(os.path.dirname(bak_path), exist_ok=True)
            bak: dict[str, Any] = {}
            if os.path.isfile(bak_path):
                try:
                    with open(bak_path, encoding="utf-8") as fh:
                        bak = json.load(fh)
                except (OSError, ValueError):
                    bak = {}
            saved_rtc = bak.setdefault("schemes_rtcwake", {})
            schemes = (st.setdefault("power_schemes", {})).setdefault("schemes", {})
            for guid, meta in schemes.items():
                if guid not in saved_rtc:
                    saved_rtc[guid] = {
                        "dc": int(meta.get("rtcwake_dc", 2)),
                        "ac": int(meta.get("rtcwake_ac", 2)),
                    }
                meta["rtcwake_dc"] = 0
            with open(bak_path, "w", encoding="utf-8", newline="\n") as fh:
                json.dump(bak, fh, indent=2)
            return len(schemes)

        cnt_rtc = update_state(_apply_wake_guard)
        return (
            True,
            0,
            f"Disabled battery wake timers across {cnt_rtc} power plan(s) (reversible via Restore Saved Power Settings).\n",
            "",
        )

    # 6. features.presets: apply disable_fast_startup
    if "Fast Startup turned off" in s and "HiberbootEnabled" in s:
        st_now = load_state()
        if not bool(st_now.get("is_admin", True)):
            return (
                True,
                1,
                "",
                "Administrator permission is required to turn off Fast Startup. Right-click Launch Ally Companion.cmd and choose Run as administrator.\n",
            )

        def _disable_fast(st: dict) -> None:
            uname = str(st.get("username") or "player")
            bak_path = win_to_sim_path(
                f"C:\\Users\\{uname}\\.ally-companion\\preset_backup.json", require_mounted_drive=True
            )
            os.makedirs(os.path.dirname(bak_path), exist_ok=True)
            bak: dict[str, Any] = {}
            if os.path.isfile(bak_path):
                try:
                    with open(bak_path, encoding="utf-8") as fh:
                        bak = json.load(fh)
                except (OSError, ValueError):
                    bak = {}
            found_hb, cur_hb = reg_get_value(
                st, "HKLM", ["SYSTEM", "CurrentControlSet", "Control", "Session Manager", "Power"], "HiberbootEnabled"
            )
            if "hiberboot" not in bak and found_hb and cur_hb is not None:
                bak["hiberboot"] = int(cur_hb)
                with open(bak_path, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(bak, fh, indent=2)
            reg_set_value(
                st, "HKLM", ["SYSTEM", "CurrentControlSet", "Control", "Session Manager", "Power"], "HiberbootEnabled", 0
            )

        update_state(_disable_fast)
        return True, 0, "Fast Startup turned off (reversible via Restore Saved Power Settings).\n", ""

    # 7. features.presets: restore_windows_defaults (recorded values only, where the app's value is still set)
    if "saved power setting(s)" in s and "preset_backup.json" in s:
        def _restore_defaults(st: dict) -> tuple[int, str]:
            uname = str(st.get("username") or "player")
            is_admin = bool(st.get("is_admin", True))
            bak_path = win_to_sim_path(f"C:\\Users\\{uname}\\.ally-companion\\preset_backup.json")
            if not os.path.isfile(bak_path):
                return 0, "Nothing to restore: Ally Companion has no saved power settings on this handheld.\n"
            with open(bak_path, encoding="utf-8") as fh:
                bak: dict[str, Any] = json.load(fh)
            schemes = (st.setdefault("power_schemes", {})).setdefault("schemes", {})
            restored = 0
            for guid, meta in schemes.items():
                legacy = {"dc": bak.get("pbutton_dc"), "ac": bak.get("pbutton_ac")}
                saved_pb = (bak.get("schemes_pbutton") or {}).get(guid, legacy)
                saved_rtc = (bak.get("schemes_rtcwake") or {}).get(guid, {})
                for key, app_value, saved in (
                    ("pbutton_dc", 2, saved_pb.get("dc")),
                    ("pbutton_ac", 2, saved_pb.get("ac")),
                    ("rtcwake_dc", 0, saved_rtc.get("dc")),
                ):
                    if saved is not None and int(meta.get(key, -1)) == app_value and int(saved) != app_value:
                        meta[key] = int(saved)
                        restored += 1

            hb_path = ["SYSTEM", "CurrentControlSet", "Control", "Session Manager", "Power"]
            found_hb, cur_hb = reg_get_value(st, "HKLM", hb_path, "HiberbootEnabled")
            needs_hb = bool(bak.get("hiberboot")) and found_hb and cur_hb is not None and int(cur_hb) == 0
            if not is_admin and (needs_hb or bak.get("wifi_pnp")):
                for k_drop in ("schemes_pbutton", "schemes_rtcwake", "pbutton_dc", "pbutton_ac"):
                    bak.pop(k_drop, None)
                with open(bak_path, "w", encoding="utf-8", newline="\n") as fh:
                    json.dump(bak, fh, indent=2)
                return 1, "Administrator permission is required to restore Fast Startup or legacy registry backups."
            if needs_hb:
                reg_set_value(st, "HKLM", hb_path, "HiberbootEnabled", int(bak["hiberboot"]))
                restored += 1
            os.remove(bak_path)
            return 0, f"Restored {restored} saved power setting(s).\n"

        rc, msg = update_state(_restore_defaults)
        return (True, 0, msg, "") if rc == 0 else (True, 1, "", msg + "\n")

    # 8. features.storage.request_graceful_steam_shutdown
    if "Get-ActiveSteamNames" in s and "AllyCompanion_SteamShutdown_" in s:
        def _close_steam(st: dict) -> dict:
            procs = [str(p) for p in (st.get("processes") or [])]
            active_steam = [p for p in procs if p.lower() in ("steam", "steamwebhelper", "steamservice")]
            if not active_steam:
                return {
                    "ok": True,
                    "already_closed": True,
                    "closed": True,
                    "elapsed_seconds": 0.0,
                    "remaining_processes": [],
                }
            st["processes"] = [p for p in procs if p.lower() not in ("steam", "steamwebhelper", "steamservice")]
            if isinstance(st.get("process_details"), list):
                st["process_details"] = [
                    d
                    for d in st["process_details"]
                    if str(d.get("name") or "").lower() not in ("steam", "steamwebhelper", "steamservice")
                ]
            return {
                "ok": True,
                "already_closed": False,
                "closed": True,
                "elapsed_seconds": 0.15,
                "remaining_processes": [],
            }

        res_obj = update_state(_close_steam)
        return True, 0, json.dumps(res_obj, separators=(",", ":")) + "\n", ""

    # 9. features.streaming.launch_streaming_app
    if "AllyCompanionLaunch_" in s and "$appId =" in s:
        m_app = re.search(r"\$appId\s*=\s*'([^']+)'", s)
        m_loc = re.search(r"\$isLocal\s*=\s*\$(true|false)", s, flags=re.IGNORECASE)
        app_id = (m_app.group(1) if m_app else "").strip().lower()
        is_local = (m_loc.group(1).lower() == "true") if m_loc else False
        st = load_state()
        uname = str(st.get("username") or "player")

        candidates_map = {
            "moonlight": [
                r"C:\Program Files\Moonlight Game Streaming\Moonlight.exe",
                r"C:\Program Files (x86)\Moonlight Game Streaming\Moonlight.exe",
            ],
            "chiaki_ng": [
                r"C:\Program Files\chiaki-ng\chiaki.exe",
                f"C:\\Users\\{uname}\\AppData\\Local\\Programs\\chiaki-ng\\chiaki.exe",
            ],
            "es_de": [
                f"C:\\Users\\{uname}\\EmuDeck\\EmulationStation-DE\\ES-DE.exe",
                f"C:\\Users\\{uname}\\AppData\\Roaming\\EmuDeck\\EmulationStation-DE\\ES-DE.exe",
                r"C:\Program Files\ES-DE\ES-DE.exe",
            ],
            "greenlight": [
                f"C:\\Users\\{uname}\\AppData\\Local\\Programs\\greenlight\\Greenlight.exe",
            ],
            "xbox_app": ["explorer.exe"],
            "steam_bigpicture": ["explorer.exe"],
        }
        target_exe = ""
        for cand in candidates_map.get(app_id, []):
            if cand == "explorer.exe" or os.path.isfile(win_to_sim_path(cand)):
                target_exe = cand
                break
        if not target_exe:
            payload = {
                "ok": False,
                "app_id": app_id,
                "error": f"Application '{app_id}' is not installed on this handheld.",
            }
            return True, 0, json.dumps(payload, separators=(",", ":")) + "\n", ""

        def _rec_launch(st_mut: dict) -> None:
            st_mut.setdefault("launched_apps", []).append({"app_id": app_id, "exe": target_exe})

        update_state(_rec_launch)
        method = "direct_session1" if is_local else "scheduled_task_session1"
        payload = {"ok": True, "app_id": app_id, "launched": target_exe, "method": method}
        return True, 0, json.dumps(payload, separators=(",", ":")) + "\n", ""

    # 10a. features.rescue._LIST_USER_PROCESSES_PS
    if "Win32_Process" in s and "SessionId > 0" in s and "MainWindowTitle" in s:
        st = load_state()
        items_out: list[dict[str, Any]] = []
        for p in _get_process_table(st):
            pid_val = int(p.get("pid", 0))
            sess_val = int(p.get("session_id", 0))
            if pid_val <= 4 or sess_val <= 0:
                continue
            raw_mem_mb = p.get("memory_mb")
            if raw_mem_mb is not None:
                mem_mb = round(float(raw_mem_mb), 1)
            else:
                mem_k_digits = re.sub(r"[^0-9]", "", str(p.get("mem_k") or "0"))
                mem_mb = round(float(int(mem_k_digits or "0")) / 1024.0, 1)
            items_out.append({
                "pid": pid_val,
                "process_name": str(p.get("name") or p.get("process_name") or ""),
                "session_id": sess_val,
                "window_title": str(p.get("window_title") or ""),
                "responding": bool(p.get("responding", True)),
                "exe_path": str(p.get("path") or p.get("exe_path") or ""),
                "memory_mb": mem_mb,
            })
        return True, 0, json.dumps(items_out, separators=(",", ":")) + "\n", ""

    # 10b. features.rescue._build_close_process_powershell
    if "ConvertFrom-HexUtf8" in s and "$targetPid =" in s and "$expectedStem =" in s:
        m_pid = re.search(r"\$targetPid\s*=\s*(-?\d+)", s)
        m_exp = re.search(r"\$expectedStem\s*=\s*ConvertFrom-HexUtf8\s*'([0-9a-fA-F]*)'", s)
        m_ex_list = re.search(r"\$blockedExact\s*=\s*ConvertFrom-HexUtf8\s*'([0-9a-fA-F]*)'", s)
        m_pr_list = re.search(r"\$blockedPrefixes\s*=\s*ConvertFrom-HexUtf8\s*'([0-9a-fA-F]*)'", s)
        m_force = re.search(r"\$forceClose\s*=\s*\$(true|false)", s, flags=re.IGNORECASE)

        target_pid = int(m_pid.group(1)) if m_pid else 0
        expected_stem = bytes.fromhex(m_exp.group(1)).decode("utf-8") if m_exp else ""
        blocked_exact = set(
            json.loads(bytes.fromhex(m_ex_list.group(1)).decode("utf-8")) if m_ex_list else []
        )
        blocked_prefixes = tuple(
            json.loads(bytes.fromhex(m_pr_list.group(1)).decode("utf-8")) if m_pr_list else []
        )
        force_close = (m_force.group(1).lower() == "true") if m_force else False

        def _mut_close_proc(st_m: dict) -> dict[str, Any]:
            if target_pid <= 4:
                return {
                    "ok": False,
                    "error_code": "protected_pid",
                    "error": f"System PID {target_pid} cannot be targeted.",
                }
            table = _get_process_table(st_m)
            found_proc = next((p for p in table if int(p.get("pid", 0)) == target_pid), None)
            if found_proc is None:
                return {
                    "ok": True,
                    "closed": True,
                    "already_exited": True,
                    "forced": False,
                    "graceful_attempted": False,
                    "method": "already_exited",
                    "pid": target_pid,
                    "process_name": expected_stem,
                }
            sess_id = int(found_proc.get("session_id", 0))
            actual_name = str(found_proc.get("name") or found_proc.get("process_name") or "")
            actual_stem = re.sub(r"\.exe$", "", actual_name.strip().lower())
            if sess_id <= 0:
                return {
                    "ok": False,
                    "error_code": "session_zero",
                    "error": f"Refusing to terminate Session 0 service process {actual_name} (PID {target_pid}).",
                    "actual_process_name": actual_name,
                    "session_id": sess_id,
                }
            if actual_stem != expected_stem:
                return {
                    "ok": False,
                    "error_code": "pid_reuse_mismatch",
                    "error": (
                        f"PID {target_pid} now belongs to '{actual_name}' instead of '{expected_stem}'; "
                        "aborting to prevent closing the wrong app."
                    ),
                    "actual_process_name": actual_name,
                    "session_id": sess_id,
                }
            compact_stem = re.sub(r"[\s_-]+", "", actual_stem)
            compact_exact = {re.sub(r"[\s_-]+", "", str(x)) for x in blocked_exact}
            if (
                actual_stem in blocked_exact
                or compact_stem in compact_exact
                or any(
                    actual_stem.startswith(str(pref))
                    or (
                        re.sub(r"[\s_-]+", "", str(pref))
                        and compact_stem.startswith(re.sub(r"[\s_-]+", "", str(pref)))
                    )
                    for pref in blocked_prefixes
                )
            ):
                return {
                    "ok": False,
                    "error_code": "protected_process",
                    "error": f"Process '{actual_name}' is protected and cannot be closed.",
                    "actual_process_name": actual_name,
                    "session_id": sess_id,
                }
            exe_path = str(found_proc.get("path") or found_proc.get("exe_path") or "").strip()
            if not exe_path:
                return {
                    "ok": False,
                    "error_code": "unverifiable_path",
                    "error": f"Executable path for '{actual_name}' (PID {target_pid}) could not be verified.",
                    "actual_process_name": actual_name,
                    "session_id": sess_id,
                }
            norm_path = exe_path.replace("/", "\\").lower()
            for nt_pref in ("\\\\?\\", "\\??\\"):
                norm_path = norm_path.removeprefix(nt_pref)
            if (
                not re.match(r"^[a-z]:\\", norm_path)
                or re.match(
                    r"^[a-z]:\\(?:windows|programdata\\ssh|program files\\asus|program files \(x86\)\\asus|program files\\lenovo\\legionspace|program files \(x86\)\\lenovo\\legionspace|program files\\msi|program files \(x86\)\\msi)(?:\\|$)",
                    norm_path,
                )
                or re.search(r"(?:window|winnt|progra)[a-z0-9_$-]*~\d+", norm_path)
            ):
                return {
                    "ok": False,
                    "error_code": "protected_path",
                    "error": f"Protected binary path '{exe_path}' cannot be terminated.",
                    "actual_process_name": actual_name,
                    "exe_path": exe_path,
                    "session_id": sess_id,
                }

            if isinstance(st_m.get("process_details"), list):
                st_m["process_details"] = [
                    d for d in st_m["process_details"] if int(d.get("pid", 0)) != target_pid
                ]
            else:
                st_m["process_details"] = [d for d in table if int(d.get("pid", 0)) != target_pid]

            rem_stems = {
                re.sub(r"\.exe$", "", str(d.get("name") or "").strip().lower())
                for d in st_m["process_details"]
            }
            if actual_stem not in rem_stems and isinstance(st_m.get("processes"), list):
                st_m["processes"] = [
                    pname
                    for pname in st_m["processes"]
                    if re.sub(r"\.exe$", "", str(pname).strip().lower()) != actual_stem
                ]
            return {
                "ok": True,
                "closed": True,
                "already_exited": False,
                "forced": force_close,
                "graceful_attempted": not force_close,
                "method": "forced" if force_close else "graceful",
                "pid": target_pid,
                "process_name": actual_name,
                "exe_path": exe_path,
                "session_id": sess_id,
            }

        res_close = update_state(_mut_close_proc)
        return True, 0, json.dumps(res_close, separators=(",", ":")) + "\n", ""

    # 11. features.capabilities: register_nxm_bridge
    if "HKCU:\\Software\\Classes\\nxm" in s:
        is_unregister = "registered = $false" in s

        def _mut_nxm(st_m: dict) -> dict[str, Any]:
            nxm_parts = ["Software", "Classes", "nxm"]
            cmd_parts = ["Software", "Classes", "nxm", "shell", "open", "command"]
            if is_unregister:
                ok_prev, prev_cmd = reg_get_value(st_m, "HKCU", nxm_parts, "AllyCompanionPrevCommand")
                _ok_desc, prev_desc = reg_get_value(st_m, "HKCU", nxm_parts, "AllyCompanionPrevDescription")
                if ok_prev and str(prev_cmd or "").strip():
                    reg_set_value(st_m, "HKCU", cmd_parts, "", str(prev_cmd))
                    reg_set_value(st_m, "HKCU", nxm_parts, "", str(prev_desc or "URL:Nexus Mod Protocol"))
                    node = reg_get_node(st_m, "HKCU", nxm_parts, create=False)
                    if isinstance(node, dict) and isinstance(node.get("__values__"), dict):
                        for drop_k in ("AllyCompanionPrevCommand", "AllyCompanionPrevDescription", "AllyCompanionManaged"):
                            node["__values__"].pop(drop_k, None)
                    return {"ok": True, "registered": False, "restored_previous": True}
                classes_node = reg_get_node(st_m, "HKCU", ["Software", "Classes"], create=False)
                if isinstance(classes_node, dict):
                    classes_node.pop("nxm", None)
                return {"ok": True, "registered": False, "restored_previous": False}

            ok_cur, cur_cmd = reg_get_value(st_m, "HKCU", cmd_parts, "")
            ok_root_d, cur_desc = reg_get_value(st_m, "HKCU", nxm_parts, "")
            cur_cmd_s = str(cur_cmd or "").strip()
            if ok_cur and cur_cmd_s and not re.search(r"ally[-_]companion", cur_cmd_s, flags=re.IGNORECASE):
                reg_set_value(st_m, "HKCU", nxm_parts, "AllyCompanionPrevCommand", cur_cmd_s)
                if ok_root_d and str(cur_desc or "").strip():
                    reg_set_value(st_m, "HKCU", nxm_parts, "AllyCompanionPrevDescription", str(cur_desc))
            handler_cmd = '"C:\\Program Files\\Python311\\python.exe" -m ally_companion nxm "%1"'
            reg_set_value(st_m, "HKCU", nxm_parts, "AllyCompanionManaged", "1")
            reg_set_value(st_m, "HKCU", nxm_parts, "", "URL:Nexus Mod Protocol")
            reg_set_value(st_m, "HKCU", nxm_parts, "URL Protocol", "")
            reg_set_value(st_m, "HKCU", cmd_parts, "", handler_cmd)
            return {"ok": True, "registered": True, "handler": handler_cmd}

        nxm_out = update_state(_mut_nxm)
        return True, 0, json.dumps(nxm_out, separators=(",", ":")) + "\n", ""

    return False, 0, "", ""


def _execute_format_volume(stage: str, env_vars: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    raw_letter = _parse_flag_arg(stage, "DriveLetter", env_vars).rstrip(":\\/").upper()
    if not raw_letter:
        m_pos = re.search(r"Format-Volume\s+([A-Za-z])\b", stage, flags=re.IGNORECASE)
        if m_pos:
            raw_letter = m_pos.group(1).upper()
    if not raw_letter or len(raw_letter) != 1 or not raw_letter.isalpha():
        raise RuntimeError("Format-Volume requires a valid -DriveLetter parameter.")
    if raw_letter == "C":
        raise RuntimeError("Cannot format system or boot volume C:.")

    new_fs = _parse_flag_arg(stage, "FileSystem", env_vars) or "NTFS"
    if new_fs.upper() == "NTFS":
        canonical_fs = "NTFS"
    elif new_fs.upper() == "EXFAT":
        canonical_fs = "exFAT"
    else:
        canonical_fs = new_fs

    has_label_flag = bool(re.search(r"-NewFileSystemLabel\b", stage, flags=re.IGNORECASE))
    new_label = _parse_flag_arg(stage, "NewFileSystemLabel", env_vars)

    def _mut_format(st: dict) -> dict[str, Any]:
        if not bool(st.get("is_admin", True)):
            raise RuntimeError("Access denied: Administrator privileges are required for Format-Volume.")
        vols = st.get("volumes") or {}
        if raw_letter not in vols:
            raise RuntimeError(f"No MSFT_Volume objects found with property 'DriveLetter' equal to '{raw_letter}'.")

        drive_dir = os.path.join(DRIVES_ROOT, raw_letter)
        os.makedirs(drive_dir, exist_ok=True)
        for entry in os.listdir(drive_dir):
            full = os.path.join(drive_dir, entry)
            if os.path.isdir(full) and not os.path.islink(full):
                shutil.rmtree(full)
            else:
                os.unlink(full)

        vol = vols[raw_letter]
        tot = int(vol.get("total_bytes") or (512 * (1024**3)))
        overhead = min(tot // 20, 64 * 1024 * 1024)
        vol["fs"] = canonical_fs
        if has_label_flag:
            vol["label"] = new_label
        vol["free_bytes"] = max(0, tot - overhead)
        vol["health_status"] = "Healthy"

        return _build_volumes_cdxml(st, drive_filter=raw_letter)[0]

    return [update_state(_mut_format)]


def _execute_icacls(cmd_text: str, env_vars: dict[str, Any]) -> list[str]:
    expanded = _expand_inline_ps_expr(cmd_text, env_vars)
    rest = re.sub(r"^icacls(?:\.exe)?\s*", "", expanded, flags=re.IGNORECASE).strip()
    m_target = re.match(r"^(?:'([^']+)'|\"([^\"]+)\"|([^\s]+))(.*)$", rest)
    target_win = ""
    tail = rest
    if m_target:
        target_win = (m_target.group(1) or m_target.group(2) or m_target.group(3) or "").strip()
        tail = (m_target.group(4) or "").strip()
    if target_win.startswith("$") and re.fullmatch(r"\$[A-Za-z0-9_]+", target_win):
        target_win = str(env_vars.get(target_win[1:], target_win))

    grants: list[str] = [
        (m.group(1) or m.group(2) or m.group(3) or "").strip()
        for m in re.finditer(r"/grant(?::r)?\s+(?:'([^']+)'|\"([^\"]+)\"|([^\s|;]+))", tail, flags=re.IGNORECASE)
    ]

    fail_rc_raw = os.environ.get("ALLY_SIM_FAIL_ICACLS_RC", "").strip()
    if fail_rc_raw.lstrip("-").isdigit() and int(fail_rc_raw) != 0:
        env_vars["LASTEXITCODE"] = int(fail_rc_raw)
        return ["Access is denied."]

    m_drive = re.match(r"^([A-Za-z]):", target_win)
    if m_drive:
        letter = m_drive.group(1).upper()

        def _mut_acl(st_m: dict) -> None:
            vols = st_m.get("volumes") or {}
            if letter in vols and isinstance(vols[letter], dict):
                acl_list = vols[letter].setdefault("ntfs_acls", [])
                for ace in grants:
                    if ace and ace not in acl_list:
                        acl_list.append(ace)

        update_state(_mut_acl)

    env_vars["LASTEXITCODE"] = 0
    return ["Successfully processed 1 files; Failed processing 0 files"]


def _execute_write_volume_cache(stage: str, env_vars: dict[str, Any]) -> list[Any]:
    dl = _parse_flag_arg(stage, "DriveLetter", env_vars).rstrip(":\\/").upper()
    if not dl:
        m_pos = re.match(r"^Write-VolumeCache\s+['\"]?([A-Za-z])['\"]?(?:\s|$)", stage, flags=re.IGNORECASE)
        if m_pos:
            dl = m_pos.group(1).upper()
    if dl and len(dl) == 1 and dl.isalpha():
        def _mark_flushed(st_m: dict) -> None:
            vols = st_m.get("volumes") or {}
            if dl in vols and isinstance(vols[dl], dict):
                vols[dl]["cache_flushed"] = True

        update_state(_mark_flushed)
    return []


def _eval_source_cmdlet(
    stage: str,
    st: dict[str, Any],
    env_vars: dict[str, Any] | None = None,
) -> tuple[bool, Any]:
    """Return (handled, pipeline_list_or_scalar)."""
    eff_env = env_vars if env_vars is not None else {}
    s = stage.strip()
    if s.startswith("&"):
        s = re.sub(r"^&\s+", "", s).strip()
        if len(s) >= 2 and s[0] in ("'", '"') and s[0] in s[1:]:
            q = s[0]
            end_q = s.find(q, 1)
            s = s[1:end_q] + s[end_q + 1 :]

    # Empty array literal `@()`
    if s == "@()":
        return True, []

    # Write-VolumeCache
    if re.match(r"^Write-VolumeCache\b", s, flags=re.IGNORECASE):
        return True, _execute_write_volume_cache(s, eff_env)

    # icacls / icacls.exe (including well-known SID grants such as *S-1-5-11:(OI)(CI)M)
    if re.match(r"^icacls(?:\.exe)?\b", s, flags=re.IGNORECASE):
        return True, _execute_icacls(s, eff_env)

    # Test-Path
    if re.match(r"^Test-Path\b", s, flags=re.IGNORECASE):
        s_exp = _expand_inline_ps_expr(s, eff_env)
        tp = _parse_flag_arg(s_exp, "Path", eff_env) or _parse_flag_arg(s_exp, "LiteralPath", eff_env)
        if not tp:
            m_tp = re.match(r"^Test-Path\s+(?:'([^']+)'|\"([^\"]+)\"|([^\s|;]+))", s_exp, flags=re.IGNORECASE)
            if m_tp:
                tp = m_tp.group(1) or m_tp.group(2) or m_tp.group(3) or ""
        tp_clean = tp.strip().strip("'\"")
        if re.match(r"^(?:Registry::|HKLM:|HKCU:|HKCR:|HKU:|HKEY_)", tp_clean, flags=re.IGNORECASE):
            try:
                hive, parts = parse_registry_path(tp_clean)
                return True, [reg_get_node(st, hive, parts, create=False) is not None]
            except KeyError:
                return True, [False]
        return True, [os.path.exists(win_to_sim_path(tp_clean))]

    # Get-CimInstance / Get-WmiObject
    m_cim_verb = re.match(r"^(Get-CimInstance|Get-WmiObject)\b(.*)$", s, flags=re.IGNORECASE)
    if m_cim_verb:
        is_wmi_dcom = m_cim_verb.group(1).lower() == "get-wmiobject"
        rest = m_cim_verb.group(2).strip()
        ns = _parse_flag_arg(s, "Namespace", eff_env) or "root/cimv2"
        cls_name = _parse_flag_arg(s, "ClassName", eff_env) or _parse_flag_arg(s, "Class", eff_env)
        wql_filter = _parse_flag_arg(s, "Filter", eff_env)
        if not cls_name:
            stripped = re.sub(
                r"-(?:Namespace|Filter|ErrorAction)\s+(?:'[^']*'|\"[^\"]*\"|\S+)",
                "",
                rest,
                flags=re.IGNORECASE,
            ).strip()
            m_pos = re.match(r"^['\"]?([A-Za-z0-9_]+)['\"]?", stripped)
            if m_pos:
                cls_name = m_pos.group(1)
        objs = _build_cim_objects(cls_name, ns, is_wmi_dcom, st)
        if wql_filter:
            objs = _apply_wql_filter(objs, wql_filter)
        return True, objs

    # Get-PhysicalDisk
    if re.match(r"^Get-PhysicalDisk\b", s, flags=re.IGNORECASE):
        out = []
        for d in st.get("disks") or []:
            out.append({
                "DeviceId": str(d.get("DeviceId", d.get("Number", 0))),
                "FriendlyName": str(d.get("FriendlyName") or "Disk"),
                "MediaType": str(d.get("MediaType") or "Unspecified"),
                "BusType": str(d.get("BusType") or "NVMe"),
                "HealthStatus": str(d.get("HealthStatus") or "Healthy"),
                "OperationalStatus": "OK",
                "Size": int(d.get("Size") or 0),
            })
        dn = _parse_flag_arg(s, "DeviceNumber", eff_env)
        if dn.isdigit():
            out = [d for d in out if str(d.get("DeviceId")) == dn]
        return True, out

    # Get-Disk
    if re.match(r"^Get-Disk\b", s, flags=re.IGNORECASE):
        disks = []
        for d in st.get("disks") or []:
            disks.append({
                "Number": int(d.get("Number", 0)),
                "DeviceId": str(d.get("DeviceId", d.get("Number", 0))),
                "FriendlyName": str(d.get("FriendlyName") or "Disk"),
                "MediaType": str(d.get("MediaType") or "Unspecified"),
                "BusType": str(d.get("BusType") or "NVMe"),
                "PartitionStyle": str(d.get("PartitionStyle") or "GPT"),
                "HealthStatus": str(d.get("HealthStatus") or "Healthy"),
                "OperationalStatus": str(d.get("OperationalStatus") or "Online"),
                "Size": int(d.get("Size") or 0),
                "IsBoot": bool(d.get("IsBoot", False)),
                "IsSystem": bool(d.get("IsSystem", False)),
                "IsReadOnly": bool(d.get("IsReadOnly", False)),
            })
        num_str = _parse_flag_arg(s, "Number", eff_env)
        if num_str.isdigit():
            disks = [d for d in disks if int(d.get("Number", -1)) == int(num_str)]
        return True, disks

    # Get-Partition
    if re.match(r"^Get-Partition\b", s, flags=re.IGNORECASE):
        parts = []
        for p in st.get("partitions") or []:
            parts.append({
                "DiskNumber": int(p.get("DiskNumber", 0)),
                "PartitionNumber": int(p.get("PartitionNumber", 1)),
                "DriveLetter": p.get("DriveLetter"),
                "Size": int(p.get("Size") or 0),
                "Type": str(p.get("Type") or "Basic"),
                "GptType": p.get("GptType"),
                "IsBoot": bool(p.get("IsBoot", False)),
                "IsSystem": bool(p.get("IsSystem", False)),
                "IsOffline": bool(p.get("IsOffline", False)),
                "IsReadOnly": bool(p.get("IsReadOnly", False)),
            })
        dl = _parse_flag_arg(s, "DriveLetter", eff_env).rstrip(":\\/").upper()
        dn = _parse_flag_arg(s, "DiskNumber", eff_env)
        if dl:
            parts = [p for p in parts if str(p.get("DriveLetter") or "").upper() == dl]
        if dn.isdigit():
            parts = [p for p in parts if int(p.get("DiskNumber", -1)) == int(dn)]
        return True, parts

    # Get-Volume
    if re.match(r"^Get-Volume\b", s, flags=re.IGNORECASE):
        dl = _parse_flag_arg(s, "DriveLetter", eff_env)
        if not dl:
            m_pos = re.match(r"^Get-Volume\s+['\"]?([A-Za-z])['\"]?(?:\s|$)", s, flags=re.IGNORECASE)
            if m_pos:
                dl = m_pos.group(1)
        return True, _build_volumes_cdxml(st, drive_filter=dl)

    # Format-Volume
    if re.match(r"^Format-Volume\b", s, flags=re.IGNORECASE):
        return True, _execute_format_volume(s, eff_env)

    # Get-MpComputerStatus
    if re.match(r"^Get-MpComputerStatus\b", s, flags=re.IGNORECASE):
        return True, [dict(st.get("defender") or {})]

    # Get-Service
    if re.match(r"^Get-Service\b", s, flags=re.IGNORECASE):
        svcs = [_project_service_ps51(v) for v in (st.get("services") or {}).values()]
        names = _parse_list_flag_arg(s, "Name")
        if not names:
            m_pos = re.match(r"^Get-Service\s+([A-Za-z0-9_,*?-]+)", s, flags=re.IGNORECASE)
            if m_pos and not m_pos.group(1).startswith("-"):
                names = [x.strip() for x in m_pos.group(1).split(",") if x.strip()]
        if names:
            pats = [n.lower() for n in names]
            svcs = [
                svc
                for svc in svcs
                if any(fnmatch.fnmatchcase(str(svc.get("Name") or "").lower(), pat) for pat in pats)
            ]
            if not svcs and "-erroraction silentlycontinue" not in s.lower():
                raise RuntimeError(f"Cannot find any service with service name '{','.join(names)}'.")
        return True, svcs

    # Set-Service / Start-Service / Stop-Service / Restart-Service
    m_svc_mut = re.match(r"^(Set-Service|Start-Service|Stop-Service|Restart-Service)\b", s, flags=re.IGNORECASE)
    if m_svc_mut:
        verb = m_svc_mut.group(1).lower()
        svc_name = _parse_flag_arg(s, "Name", eff_env)
        if not svc_name:
            m_pos = re.match(r"^(?:Set|Start|Stop|Restart)-Service\s+['\"]?([A-Za-z0-9_-]+)['\"]?", s, flags=re.IGNORECASE)
            if m_pos:
                svc_name = m_pos.group(1)
        startup_type = _parse_flag_arg(s, "StartupType", eff_env)

        def _mut_svc(st_m: dict) -> dict:
            svcs = st_m.setdefault("services", {})
            target_k = next((k for k in svcs if k.lower() == svc_name.lower()), svc_name)
            rec = svcs.setdefault(
                target_k,
                {"Name": target_k, "DisplayName": target_k, "Status": "Stopped", "StartType": "Manual", "Start": 3},
            )
            if verb == "set-service" and startup_type:
                st_map = {"automatic": ("Automatic", 2), "manual": ("Manual", 3), "disabled": ("Disabled", 4)}
                lbl, num = st_map.get(startup_type.lower(), (startup_type, 3))
                rec["StartType"] = lbl
                rec["Start"] = num
                if target_k.lower() == "sshd":
                    reg_set_value(st_m, "HKLM", ["SYSTEM", "CurrentControlSet", "Services", "sshd"], "Start", num)
            elif verb in ("start-service", "restart-service"):
                rec["Status"] = "Running"
            elif verb == "stop-service":
                rec["Status"] = "Stopped"
            return _project_service_ps51(rec)

        return True, [update_state(_mut_svc)]

    # Get-NetFirewallRule
    if re.match(r"^Get-NetFirewallRule\b", s, flags=re.IGNORECASE):
        rules = [_project_firewall_ps51(r) for r in (st.get("firewall_rules") or [])]
        name_pat = _parse_flag_arg(s, "Name", eff_env)
        disp_pat = _parse_flag_arg(s, "DisplayName", eff_env)
        if name_pat:
            np_low = name_pat.lower()
            rules = [r for r in rules if fnmatch.fnmatchcase(str(r.get("Name") or "").lower(), np_low)]
        if disp_pat:
            dp_low = disp_pat.lower()
            rules = [r for r in rules if fnmatch.fnmatchcase(str(r.get("DisplayName") or "").lower(), dp_low)]
        return True, rules

    # Get-NetConnectionProfile
    if re.match(r"^Get-NetConnectionProfile\b", s, flags=re.IGNORECASE):
        return True, [_project_conn_profile_ps51(c) for c in (st.get("connection_profiles") or [])]

    # Get-Process
    if re.match(r"^Get-Process\b", s, flags=re.IGNORECASE):
        procs = []
        for p in _get_process_table(st):
            sid = int(p.get("session_id", 0))
            procs.append({
                "ProcessName": str(p.get("name") or ""),
                "Id": int(p.get("pid", 0)),
                "SI": sid,
                "SessionId": sid,
                "Path": p.get("path"),
            })
        pnames = _parse_list_flag_arg(s, "Name")
        if not pnames:
            m_pos = re.match(r"^Get-Process\s+([A-Za-z0-9_,*?-]+)", s, flags=re.IGNORECASE)
            if m_pos and not m_pos.group(1).startswith("-"):
                pnames = [x.strip() for x in m_pos.group(1).split(",") if x.strip()]
        if pnames:
            pats = [x.lower() for x in pnames]
            procs = [
                p
                for p in procs
                if any(fnmatch.fnmatchcase(p["ProcessName"].lower(), pat) for pat in pats)
            ]
        return True, procs

    # Get-ItemProperty / Get-ItemPropertyValue
    m_gip = re.match(r"^(Get-ItemProperty|Get-ItemPropertyValue)\b", s, flags=re.IGNORECASE)
    if m_gip:
        is_val_only = m_gip.group(1).lower() == "get-itempropertyvalue"
        rpath = _parse_flag_arg(s, "Path", eff_env) or _parse_flag_arg(s, "LiteralPath", eff_env)
        if not rpath:
            m_pos = re.match(
                r"^Get-ItemProperty(?:Value)?\s+(?:'([^']+)'|\"([^\"]+)\"|([^\s|;-]+))",
                s,
                flags=re.IGNORECASE,
            )
            if m_pos:
                rpath = m_pos.group(1) or m_pos.group(2) or m_pos.group(3) or ""
        vname = _parse_flag_arg(s, "Name", eff_env)
        hive, parts = parse_registry_path(rpath)
        if vname:
            ok_v, val = reg_get_value(st, hive, parts, vname)
            if not ok_v:
                return True, []
            return True, [val if is_val_only else {vname: val}]
        node = reg_get_node(st, hive, parts, create=False)
        if not node:
            return True, []
        decoded_map = {k: decode_reg_entry_for_ps(v) for k, v in (node.get("__values__") or {}).items()}
        return True, [decoded_map]

    # Set-ItemProperty
    if re.match(r"^Set-ItemProperty\b", s, flags=re.IGNORECASE):
        rpath = _parse_flag_arg(s, "Path", eff_env) or _parse_flag_arg(s, "LiteralPath", eff_env)
        if not rpath:
            m_pos = re.match(
                r"^Set-ItemProperty\s+(?:'([^']+)'|\"([^\"]+)\"|([^\s|;-]+))",
                s,
                flags=re.IGNORECASE,
            )
            if m_pos:
                rpath = m_pos.group(1) or m_pos.group(2) or m_pos.group(3) or ""
        vname = _parse_flag_arg(s, "Name", eff_env)
        vraw = _parse_flag_arg(s, "Value", eff_env)
        vtype = _parse_flag_arg(s, "Type", eff_env).lower()
        hive, parts = parse_registry_path(rpath)
        if vtype in ("dword", "qword") or re.fullmatch(r"-?\d+", vraw):
            parsed_val: Any = int(vraw)
        else:
            parsed_val = vraw

        def _mut_reg(st_m: dict) -> None:
            reg_set_value(st_m, hive, parts, vname, parsed_val)

        update_state(_mut_reg)
        return True, []

    # External CLI invocations inside PowerShell
    m_cli = re.match(
        r"^(powercfg|robocopy|ludusavi|hostname|winget|py|sc|netsh|tasklist|where)(?:\.exe)?\b(.*)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_cli:
        exe = m_cli.group(1).lower()
        rest = _expand_inline_ps_expr(m_cli.group(2).strip(), eff_env)
        rest = re.sub(r"\s*2>\s*\$null\b", "", rest, flags=re.IGNORECASE)
        import shlex

        tokens = [exe] + (shlex.split(rest) if rest else [])
        proc = subprocess.run(tokens, capture_output=True, text=True, check=False)
        eff_env["LASTEXITCODE"] = proc.returncode
        if proc.returncode != 0 and exe != "robocopy":
            raise RuntimeError((proc.stderr or proc.stdout or f"{exe} exited {proc.returncode}").strip())
        return True, [proc.stdout.rstrip("\n")]

    return False, None


def _split_pipeline(stmt: str) -> list[str]:
    stages: list[str] = []
    cur: list[str] = []
    depth_brace = 0
    depth_paren = 0
    in_sq = False
    in_dq = False
    for ch in stmt:
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif not in_sq and not in_dq:
            if ch == "{":
                depth_brace += 1
            elif ch == "}":
                depth_brace = max(0, depth_brace - 1)
            elif ch == "(":
                depth_paren += 1
            elif ch == ")":
                depth_paren = max(0, depth_paren - 1)
            elif ch == "|" and depth_brace == 0 and depth_paren == 0:
                stages.append("".join(cur).strip())
                cur = []
                continue
        cur.append(ch)
    if cur:
        stages.append("".join(cur).strip())
    return [s for s in stages if s]


def _eval_pipeline(stmt: str, env_vars: dict[str, Any]) -> tuple[bool, Any, bool]:
    """Evaluate a pipeline statement; returns (handled, value, converted_to_json)."""
    s = stmt.strip()
    if not s or s.startswith("#"):
        return True, None, False

    if re.match(r"^ConvertTo-Json\b", s, flags=re.IGNORECASE) and "-inputobject" in s.lower():
        compress = "-compress" in s.lower()
        in_raw = _parse_flag_arg(s, "InputObject", env_vars)
        if in_raw == "@()":
            target_obj: Any = []
        else:
            target_obj = _eval_value_expr(in_raw, env_vars)
        dumped = json.dumps(target_obj, separators=(",", ":")) if compress else json.dumps(target_obj, indent=2)
        return True, dumped, True

    m_prop_unwrap = re.match(r"^\((.+)\)\.([A-Za-z0-9_]+)$", s)
    if m_prop_unwrap:
        inner_ok, inner_val, _ = _eval_pipeline(m_prop_unwrap.group(1), env_vars)
        if inner_ok:
            prop = m_prop_unwrap.group(2)
            if isinstance(inner_val, dict):
                for k, v in inner_val.items():
                    if k.lower() == prop.lower():
                        return True, v, False
            return True, None, False

    stages = _split_pipeline(s)
    if not stages:
        return True, None, False

    first = stages[0]
    handled = False
    seq: list[Any] = []

    if first.startswith("@{") and first.endswith("}"):
        body = first[2:-1].strip()
        ht: dict[str, Any] = {}
        for part in re.split(r"[;\r\n]+", body):
            line = part.strip()
            if not line or "=" not in line:
                continue
            k_raw, _, v_raw = line.partition("=")
            key = k_raw.strip().strip("'\"")
            val_expr = v_raw.strip()
            ht[key] = _eval_value_expr(val_expr, env_vars)
        handled = True
        seq = [ht]
    elif first.startswith("$") and re.fullmatch(r"\$[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)?", first):
        handled = True
        val = _eval_value_expr(first, env_vars)
        seq = [] if val is None else (list(val) if isinstance(val, list) else [val])
    else:
        st = load_state()
        handled, raw_data = _eval_source_cmdlet(first, st, env_vars)
        if handled:
            if raw_data is None:
                seq = []
            elif isinstance(raw_data, list):
                seq = raw_data
            else:
                seq = [raw_data]

    if not handled:
        return False, None, False

    as_json = False
    json_compress = False

    for mod in stages[1:]:
        mlow = mod.lower()
        if mlow.startswith("out-null"):
            seq = []
            as_json = False
            continue
        if mlow.startswith(("where-object", "?")):
            m_prop = re.search(
                r"\$_\.([A-Za-z0-9_]+)\s*(?:-eq\s*['\"]?([^'\"\s}]+)['\"]?)?",
                mod,
                flags=re.IGNORECASE,
            )
            if m_prop:
                pname = m_prop.group(1).lower()
                eq_val = m_prop.group(2)
                filtered = []
                for item in seq:
                    if not isinstance(item, dict):
                        continue
                    val = next((v for k, v in item.items() if k.lower() == pname), None)
                    if eq_val is not None:
                        if str(val if val is not None else "").lower() == eq_val.lower():
                            filtered.append(item)
                    elif val:
                        filtered.append(item)
                seq = filtered
            continue
        if mlow.startswith(("select-object", "select ")):
            expand = _parse_flag_arg(mod, "ExpandProperty", env_vars)
            first_str = _parse_flag_arg(mod, "First", env_vars)
            first_n = int(first_str) if first_str.isdigit() else None
            cleaned = re.sub(r"^Select(?:-Object)?\b", "", mod, flags=re.IGNORECASE)
            cleaned = re.sub(r"-ExpandProperty\s+\S+", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"-First\s+\d+", "", cleaned, flags=re.IGNORECASE)
            cleaned = re.sub(r"-Unique\b", "", cleaned, flags=re.IGNORECASE).strip()
            props = [p.strip() for p in cleaned.split(",") if p.strip()] if cleaned else []
            seq = _select_props(seq, props, expand_prop=expand, first_n=first_n)
            continue
        if mlow.startswith("convertto-json"):
            as_json = True
            json_compress = "-compress" in mlow
            continue

    if as_json:
        if len(seq) == 0:
            return True, "", True
        payload = seq[0] if len(seq) == 1 else seq
        if json_compress:
            return True, json.dumps(payload, separators=(",", ":")), True
        return True, json.dumps(payload, indent=2), True

    if len(seq) == 0:
        return True, None, False
    if len(seq) == 1:
        return True, seq[0], False
    return True, seq, False


def _eval_value_expr(expr: str, env_vars: dict[str, Any]) -> Any:
    e = expr.strip()
    m_cast = re.match(r"^\[(string|int|int32|int64|long|double|float|bool)\]\s*(.+)$", e, flags=re.IGNORECASE)
    if m_cast:
        cast_type = m_cast.group(1).lower()
        inner_v = _eval_value_expr(m_cast.group(2), env_vars)
        if cast_type == "string":
            return "" if inner_v is None else str(inner_v)
        if cast_type in ("int", "int32", "int64", "long"):
            return 0 if inner_v is None else int(inner_v)
        if cast_type in ("double", "float"):
            return 0.0 if inner_v is None else float(inner_v)
        if cast_type == "bool":
            return bool(inner_v)

    if e.startswith("(") and e.endswith(")"):
        inner_p = e[1:-1].strip()
        m_eq_cmp = re.match(r"^(.+?)\s+-(eq|ne)\s+(.+)$", inner_p, flags=re.IGNORECASE)
        if m_eq_cmp:
            lhs = _eval_value_expr(m_eq_cmp.group(1), env_vars)
            op = m_eq_cmp.group(2).lower()
            rhs = _eval_value_expr(m_eq_cmp.group(3), env_vars)
            if isinstance(lhs, str) or isinstance(rhs, str):
                eq_res = str(lhs or "").lower() == str(rhs or "").lower()
            else:
                eq_res = lhs == rhs
            return eq_res if op == "eq" else (not eq_res)
        m_plus = re.match(r"^(.+?)\s*\+\s*(.+)$", inner_p)
        if m_plus:
            lhs_p = _eval_value_expr(m_plus.group(1), env_vars)
            rhs_p = _eval_value_expr(m_plus.group(2), env_vars)
            return f"{lhs_p if lhs_p is not None else ''}{rhs_p if rhs_p is not None else ''}"

    if e.lower() == "$true":
        return True
    if e.lower() == "$false":
        return False
    if e.lower() == "$null":
        return None
    if e == "@()":
        return []
    if len(e) >= 2 and ((e[0] == e[-1] == "'") or (e[0] == e[-1] == '"')):
        return e[1:-1]
    if re.fullmatch(r"-?\d+", e):
        return int(e)
    if re.fullmatch(r"-?\d+\.\d+", e):
        return float(e)
    m_round = re.match(
        r"^\[math\]::Round\(\(\$([A-Za-z0-9_]+)\.([A-Za-z0-9_]+)\s*/\s*1GB\),\s*(\d+)\)$",
        e,
        flags=re.IGNORECASE,
    )
    if m_round:
        obj = env_vars.get(m_round.group(1), {})
        prop = m_round.group(2).lower()
        digits = int(m_round.group(3))
        raw_v = next((v for k, v in (obj.items() if isinstance(obj, dict) else []) if k.lower() == prop), 0)
        return round(float(raw_v) / float(1024**3), digits)
    m_var_prop = re.fullmatch(r"\$([A-Za-z0-9_]+)\.([A-Za-z0-9_]+)", e)
    if m_var_prop:
        obj = env_vars.get(m_var_prop.group(1))
        prop = m_var_prop.group(2).lower()
        if isinstance(obj, dict):
            return next((v for k, v in obj.items() if k.lower() == prop), None)
        return None
    m_var = re.fullmatch(r"\$([A-Za-z0-9_]+)", e)
    if m_var:
        return env_vars.get(m_var.group(1))
    ok, val, _ = _eval_pipeline(e, env_vars)
    return val if ok else e


def _split_top_statements(script: str) -> list[str]:
    stmts: list[str] = []
    cur: list[str] = []
    depth_brace = 0
    depth_paren = 0
    in_sq = False
    in_dq = False
    for ch in script:
        if ch == "'" and not in_dq:
            in_sq = not in_sq
        elif ch == '"' and not in_sq:
            in_dq = not in_dq
        elif not in_sq and not in_dq:
            if ch == "{":
                depth_brace += 1
            elif ch == "}":
                depth_brace = max(0, depth_brace - 1)
            elif ch == "(":
                depth_paren += 1
            elif ch == ")":
                depth_paren = max(0, depth_paren - 1)
            elif ch in (";", "\n") and depth_brace == 0 and depth_paren == 0:
                piece = "".join(cur).strip()
                if piece:
                    stmts.append(piece)
                cur = []
                continue
        cur.append(ch)
    tail = "".join(cur).strip()
    if tail:
        stmts.append(tail)
    return stmts


def _format_default_output(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return "True" if val else "False"
    if isinstance(val, (str, int, float)):
        return str(val)
    return json.dumps(val, indent=2)


def main() -> int:
    os.environ["ALLY_SIM_NATIVE_PY"] = "1"
    script = _extract_ps_script(sys.argv[1:])
    if not script.strip():
        return 0

    matched, rc, out, err = _handle_known_ally_scripts(script)
    if matched:
        if out:
            sys.stdout.write(out)
        if err:
            sys.stderr.write(err)
        return rc

    # features.sd_formatter re-checks the card's identity right before Format-Volume.
    m_ident = re.search(
        r"\$nowSerial = .*?-ne '([0-9A-F]+)' -or \[int\]\$nowPart\.DiskNumber -ne (\d+).*?-ne (\d+)\) \{.*?\n\}\n",
        script,
        flags=re.DOTALL,
    )
    if m_ident:
        if m_ident.group(1) != str(load_state().get("card_serial") or "1A2B3C4D"):
            sys.stderr.write("Drive is no longer the card that was backed up; nothing was formatted.\n")
            return 1
        script = script.replace(m_ident.group(0), "")

    env_vars: dict[str, Any] = {"LASTEXITCODE": 0}
    outputs: list[str] = []

    try:
        for stmt in _split_top_statements(script):
            if (
                stmt.startswith("#")
                or re.match(
                    r"^\$(?:ErrorActionPreference|ProgressPreference|WarningPreference|VerbosePreference|InformationPreference)\s*=",
                    stmt,
                    flags=re.IGNORECASE,
                )
                or re.match(r"^\[Console\]::OutputEncoding\s*=", stmt, flags=re.IGNORECASE)
            ):
                continue
            if re.match(r"^Write-Output\b", stmt, flags=re.IGNORECASE):
                arg = re.sub(r"^Write-Output\s+", "", stmt, flags=re.IGNORECASE).strip()
                val = _eval_value_expr(arg, env_vars)
                outputs.append(_format_default_output(val))
                continue
            m_if_throw = re.match(
                r"^if\s*\((.+?)\)\s*\{\s*throw\s+(['\"])(.*?)\2\s*;?\s*\}$",
                stmt,
                flags=re.IGNORECASE | re.DOTALL,
            )
            if m_if_throw:
                cond_val = _eval_value_expr(f"({m_if_throw.group(1).strip()})", env_vars)
                if cond_val:
                    raise RuntimeError(_expand_inline_ps_expr(m_if_throw.group(3), env_vars))
                continue
            m_assign = re.match(r"^\$([A-Za-z0-9_]+)\s*=\s*(.+)$", stmt, flags=re.DOTALL)
            if m_assign:
                vname = m_assign.group(1)
                rhs = m_assign.group(2).strip()
                ok, val, _ = _eval_pipeline(rhs, env_vars)
                env_vars[vname] = val if ok else _eval_value_expr(rhs, env_vars)
                continue

            ok, val, is_json = _eval_pipeline(stmt, env_vars)
            if not ok:
                sys.stderr.write(f"PowerShell simulator: unsupported statement: {stmt}\n")
                return 1
            if is_json:
                if val:
                    outputs.append(str(val))
            elif val is not None and val != "":
                outputs.append(_format_default_output(val))
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write(f"{exc}\n")
        return 1

    if outputs:
        sys.stdout.write("\n".join(outputs) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
