#!/usr/bin/python3 -S
"""Profile initializer for the Dockerized ROG Ally test appliance."""

from __future__ import annotations

import json
import os
import pwd
import shutil
import socket
import stat
import sys

sys.path.insert(0, "/usr/local/lib/ally_sim")
from sim_common import (
    DRIVES_ROOT,
    REG_QWORD,
    STATE_PATH,
    reg_set_value,
    save_state,
)

GIB = 1024**3
MIB = 1024**2

SUPPORTED_PROFILES = (
    "fresh_rc72la",
    "brownfield_rc72la",
    "dual_ntfs_rc72la",
    "thermal_rc71l",
)

PREEXISTING_BROWNFIELD_PUBKEY = (
    "ssh-ed25519 "
    "AAAAC3NzaC1lZDI1NTE5AAAAIG5vbnBpaXByZWV4aXN0aW5na2V5Zm9yc2ltdWxhdG9y "
    "workstation-existing"
)

ACSE_UWP_PACKAGE_NAME = "B9ECED6F.ArmouryCrateSE_qmba6cd70vzyy"
ACSE_UWP_LOCALSTATE_SUBDIRS = (
    "AC_FDS",
    "Campaign",
    "ConsoleGameProfile",
    "EBWebView",
    "Featured",
    "GameLibrary",
    "GamePadCustomize",
    "GameVisual",
    "LocalData",
    "MediaGallery",
    "SlashKit",
    "Storage",
    "SystemFeature",
    "Temp",
    "ThirdPartyApp",
    "UserContent",
    "log",
)
ACSE_UWP_PROFILE_CHILDREN = {
    "AC_FDS": ("Icon", "UWPInfo"),
    "ConsoleGameProfile": ("Config", "UserProfile"),
    "GameLibrary": ("DefaultIcon", "ExternalCover", "LocalData"),
    "GamePadCustomize": ("CombKeys", "DefaultTemplates", "Presets", "Profiles", "SystemTemplates", "Templates"),
}


def _write_text(path: str, content: str, *, mode: int = 0o644) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(content)
    os.chmod(path, mode)


def _write_bytes(path: str, payload: bytes, *, mode: int = 0o644) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(payload)
    os.chmod(path, mode)


def _chown_tree(root: str, uid: int, gid: int) -> None:
    if not os.path.lexists(root):
        return
    os.lchown(root, uid, gid)
    if os.path.isdir(root) and not os.path.islink(root):
        for dirpath, dirnames, filenames in os.walk(root):
            os.lchown(dirpath, uid, gid)
            for d in dirnames:
                os.lchown(os.path.join(dirpath, d), uid, gid)
            for f in filenames:
                os.lchown(os.path.join(dirpath, f), uid, gid)


def _write_acf(steamapps_dir: str, appid: str, name: str, installdir: str, size_bytes: int, buildid: str) -> str:
    acf_path = os.path.join(steamapps_dir, f"appmanifest_{appid}.acf")
    acf_text = (
        '"AppState"\n'
        "{\n"
        f'\t"appid"\t\t"{appid}"\n'
        '\t"Universe"\t\t"1"\n'
        '\t"LauncherPath"\t\t"C:\\\\Program Files (x86)\\\\Steam\\\\steam.exe"\n'
        f'\t"name"\t\t"{name}"\n'
        '\t"StateFlags"\t\t"4"\n'
        f'\t"installdir"\t\t"{installdir}"\n'
        '\t"lastupdated"\t\t"1734739200"\n'
        '\t"LastPlayed"\t\t"1734735600"\n'
        f'\t"SizeOnDisk"\t\t"{size_bytes}"\n'
        '\t"StagingSize"\t\t"0"\n'
        f'\t"buildid"\t\t"{buildid}"\n'
        '\t"LastOwner"\t\t"76561198000000000"\n'
        '\t"UpdateResult"\t\t"0"\n'
        '\t"BytesToDownload"\t\t"0"\n'
        '\t"BytesDownloaded"\t\t"0"\n'
        '\t"BytesToStage"\t\t"0"\n'
        '\t"BytesStaged"\t\t"0"\n'
        '\t"TargetBuildID"\t\t"0"\n'
        '\t"AutoUpdateBehavior"\t\t"0"\n'
        '\t"AllowOtherDownloadsWhileRunning"\t\t"0"\n'
        '\t"ScheduledAutoUpdate"\t\t"0"\n'
        '\t"InstalledDepots"\n'
        "\t{\n"
        f'\t\t"{appid}1"\n'
        "\t\t{\n"
        '\t\t\t"manifest"\t\t"1000000000000000001"\n'
        f'\t\t\t"size"\t\t"{size_bytes}"\n'
        "\t\t}\n"
        "\t}\n"
        '\t"SharedDepots"\n'
        "\t{\n"
        "\t}\n"
        '\t"UserConfig"\n'
        "\t{\n"
        '\t\t"language"\t\t"english"\n'
        "\t}\n"
        '\t"MountedConfig"\n'
        "\t{\n"
        "\t}\n"
        "}\n"
    )
    _write_text(acf_path, acf_text)
    return acf_path


def _write_libraryfolders_vdf(steam_dir: str, entries: list[tuple[str, str, dict[str, int]]]) -> None:
    lines = ['"libraryfolders"', "{"]
    for idx, (win_lib_path, label, apps) in enumerate(entries):
        escaped_path = win_lib_path.replace("\\", "\\\\")
        lines.extend([
            f'\t"{idx}"',
            "\t{",
            f'\t\t"path"\t\t"{escaped_path}"',
            f'\t\t"label"\t\t"{label}"',
            '\t\t"contentid"\t\t"1234567890"',
            '\t\t"totalsize"\t\t"0"',
            '\t\t"update_clean_bytes_tally"\t\t"0"',
            '\t\t"time_last_update_verified"\t\t"1734739200"',
            '\t\t"apps"',
            "\t\t{",
        ])
        for appid, sz in apps.items():
            lines.append(f'\t\t\t"{appid}"\t\t"{sz}"')
        lines.extend([
            "\t\t}",
            "\t}",
        ])
    lines.append("}\n")
    _write_text(os.path.join(steam_dir, "steamapps", "libraryfolders.vdf"), "\n".join(lines))


def _make_gpt_system_partitions(c_tot: int) -> list[dict]:
    efi_sz = 260 * MIB
    msr_sz = 16 * MIB
    rec_sz = 800 * MIB
    off1 = 1 * MIB
    off2 = off1 + efi_sz
    off3 = off2 + msr_sz
    off4 = off3 + c_tot
    return [
        {
            "DiskNumber": 0,
            "PartitionNumber": 1,
            "DriveLetter": None,
            "Size": efi_sz,
            "StartingOffset": off1,
            "Type": "System",
            "WmiType": "GPT: System",
            "GptType": "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}",
            "IsBoot": False,
            "IsSystem": True,
            "IsOffline": False,
            "IsReadOnly": False,
        },
        {
            "DiskNumber": 0,
            "PartitionNumber": 2,
            "DriveLetter": None,
            "Size": msr_sz,
            "StartingOffset": off2,
            "Type": "Reserved",
            "WmiType": "GPT: Microsoft Reserved",
            "GptType": "{e3c9e316-0b5c-4db8-817d-f92df00215ae}",
            "IsBoot": False,
            "IsSystem": False,
            "IsOffline": False,
            "IsReadOnly": False,
        },
        {
            "DiskNumber": 0,
            "PartitionNumber": 3,
            "DriveLetter": "C",
            "Size": c_tot,
            "StartingOffset": off3,
            "Type": "Basic",
            "WmiType": "GPT: Basic Data",
            "GptType": "{ebd0a0a2-b9e5-4433-87c0-68b6b72699c7}",
            "IsBoot": True,
            "IsSystem": False,
            "IsOffline": False,
            "IsReadOnly": False,
        },
        {
            "DiskNumber": 0,
            "PartitionNumber": 4,
            "DriveLetter": None,
            "Size": rec_sz,
            "StartingOffset": off4,
            "Type": "Recovery",
            "WmiType": "GPT: Recovery",
            "GptType": "{de94bba4-06d1-4d40-a16a-bfd50179d6ac}",
            "IsBoot": False,
            "IsSystem": False,
            "IsOffline": False,
            "IsReadOnly": False,
        },
    ]


def _populate_acse_skeleton(c_root: str, user_root: str) -> None:
    lad_asus = os.path.join(user_root, "AppData/Local/ASUS")
    for sub in (
        "Armoury Crate Service",
        "ASUS System Control Interface",
        "GPUSwitch",
        "GamePadCustomize",
        "GameVisual",
    ):
        os.makedirs(os.path.join(lad_asus, sub), exist_ok=True)

    pd_asus = os.path.join(c_root, "ProgramData/ASUS")
    for sub in ("ARMOURY CRATE Config", "ARMOURY CRATE Service", "MyASUS"):
        os.makedirs(os.path.join(pd_asus, sub), exist_ok=True)

    uwp_ls = os.path.join(user_root, "AppData/Local/Packages", ACSE_UWP_PACKAGE_NAME, "LocalState")
    for sub in ACSE_UWP_LOCALSTATE_SUBDIRS:
        os.makedirs(os.path.join(uwp_ls, sub), exist_ok=True)
    for parent, children in ACSE_UWP_PROFILE_CHILDREN.items():
        for child in children:
            os.makedirs(os.path.join(uwp_ls, parent, child), exist_ok=True)
    _write_bytes(os.path.join(uwp_ls, "GameLibrary/GameLibrary.sqlite3"), b"SQLite format 3\x00")


def _base_state(profile: str, username: str, hostname: str) -> dict:
    is_rc71l = profile == "thermal_rc71l"
    model = "ROG Ally RC71L_RC71L" if is_rc71l else "ROG Ally X RC72LA_RC72LA"
    board_prod = "RC71L" if is_rc71l else "RC72LA"
    bios_ver = "RC71L.341" if is_rc71l else "RC72LA.313"
    bios_date = "06/15/2026" if is_rc71l else "08/03/2026"
    bios_wcf = "/Date(1781481600000)/" if is_rc71l else "/Date(1785715200000)/"
    ram_gib = 16 if is_rc71l else 24
    hiberboot = 0 if profile == "brownfield_rc72la" else 1

    state: dict = {
        "profile": profile,
        "username": username,
        "hostname": hostname,
        "is_admin": True,
        "hardware": {
            "manufacturer": "ASUSTeK COMPUTER INC.",
            "model": model,
            "baseboard_product": board_prod,
            "system_family": "ROG Ally",
            "total_ram_bytes": ram_gib * GIB,
            "total_ram_gb": float(ram_gib),
            "bios_manufacturer": "American Megatrends International, LLC.",
            "bios_version": bios_ver,
            "bios_version_label": "ALASKA - 1072009",
            "bios_release_date": bios_date,
            "bios_release_date_wcf": bios_wcf,
            "serial_number": "SIMULATED-ALLY-0001",
        },
        "os": {
            "caption": "Microsoft Windows 11 Home",
            "product_name": "Windows 10 Home",
            "display_version": "25H2",
            "version": "10.0.26200",
            "build_number": "26200",
            "ubr": 9974,
            "architecture": "64-bit",
        },
        "battery": {
            "percent": 94,
            "on_ac": True,
            "design_capacity": 40000 if is_rc71l else 80000,
            "full_charge_capacity": 39200 if is_rc71l else 69920,
            "remaining_capacity": 36848 if is_rc71l else 65725,
            "tag": 4,
            "chemistry": 1852787020,
            "voltage": 16800,
            "charge_rate": 0,
            "discharge_rate": 0,
        },
        "volumes": {},
        "disks": [],
        "partitions": [],
        "junctions": {},
        "services": {
            "sshd": {"Name": "sshd", "DisplayName": "OpenSSH SSH Server", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 1120},
            "WinDefend": {"Name": "WinDefend", "DisplayName": "Microsoft Defender Antivirus Service", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 1360},
            "RustDesk": {"Name": "RustDesk", "DisplayName": "RustDesk Service", "Status": "Stopped", "StartType": "Manual", "Start": 3, "ProcessId": 0},
            "ArmouryCrateControlInterface": {"Name": "ArmouryCrateControlInterface", "DisplayName": "ArmouryCrateControlInterface", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 1820},
            "ArmouryCrateSEService": {"Name": "ArmouryCrateSEService", "DisplayName": "ARMOURY CRATE SE Service", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 1884},
            "AsusAppService": {"Name": "AsusAppService", "DisplayName": "ASUS App Service", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 1920},
            "ASUSOptimization": {"Name": "ASUSOptimization", "DisplayName": "ASUS Optimization", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 1960},
            "ASUSSoftwareManager": {"Name": "ASUSSoftwareManager", "DisplayName": "ASUS Software Manager", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 2012},
            "ASUSSwitch": {"Name": "ASUSSwitch", "DisplayName": "ASUS Switch", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 2048},
            "ASUSSystemAnalysis": {"Name": "ASUSSystemAnalysis", "DisplayName": "ASUS System Analysis", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 2096},
            "ASUSSystemDiagnosis": {"Name": "ASUSSystemDiagnosis", "DisplayName": "ASUS System Diagnosis", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 2132},
            "GamingServices": {"Name": "GamingServices", "DisplayName": "Gaming Services", "Status": "Running", "StartType": "Automatic", "Start": 2, "ProcessId": 2300},
            "GamingServicesNet": {"Name": "GamingServicesNet", "DisplayName": "Gaming Services Network", "Status": "Running", "StartType": "Manual", "Start": 3, "ProcessId": 2348},
            "XboxService": {"Name": "XboxService", "DisplayName": "Xbox App Services", "Status": "Stopped", "StartType": "Manual", "Start": 3, "ProcessId": 0},
            "XboxGipSvc": {"Name": "XboxGipSvc", "DisplayName": "Xbox Accessory Management Service", "Status": "Stopped", "StartType": "Manual", "Start": 3, "ProcessId": 0},
            "XboxNetApiSvc": {"Name": "XboxNetApiSvc", "DisplayName": "Xbox Live Networking Service", "Status": "Stopped", "StartType": "Manual", "Start": 3, "ProcessId": 0},
        },
        "defender": {
            "AntivirusEnabled": True,
            "AMServiceEnabled": True,
            "AntispywareEnabled": True,
            "BehaviorMonitorEnabled": True,
            "IoavProtectionEnabled": True,
            "NISEnabled": True,
            "OnAccessProtectionEnabled": True,
            "RealTimeProtectionEnabled": True,
        },
        "firewall_rules": [
            {
                "InstanceID": "OpenSSH-Server-In-TCP",
                "Name": "OpenSSH-Server-In-TCP",
                "DisplayName": "OpenSSH SSH Server (sshd)",
                "Enabled": True,
                "Direction": "Inbound",
                "Action": "Allow",
                "Profile": "Private",
                "Protocol": "TCP",
                "LocalPort": "22",
                "RemoteAddress": ["100.64.0.0/10", "192.168.1.0/24"],
            }
        ],
        "connection_profiles": [
            {"Name": "HomeWiFi-Sim", "InterfaceAlias": "Wi-Fi 2", "NetworkCategory": 1, "IPv4Connectivity": 4, "IPv6Connectivity": 1},
            {"Name": "Tailscale", "InterfaceAlias": "Tailscale", "NetworkCategory": 1, "IPv4Connectivity": 4, "IPv6Connectivity": 4},
        ],
        "video_controller": {
            "Name": "AMD Radeon Graphics",
            "DriverVersion": "32.0.32015.14001",
            "DriverDate": "/Date(1793059200000)/",
            "AdapterCompatibility": "Advanced Micro Devices, Inc.",
            "Status": "OK",
        },
        "network_adapters": [
            {
                "DeviceID": "1",
                "Name": "MediaTek Wi-Fi 6E MT7922 (RZ616) 160MHz Wireless LAN Card",
                "NetConnectionID": "Wi-Fi 2",
                "Manufacturer": "MediaTek, Inc.",
                "AdapterType": "Ethernet 802.3",
                "PhysicalAdapter": True,
                "NetEnabled": True,
                "Speed": 1201000000,
            }
        ],
        "drivers": [
            {
                "DeviceName": "AMD Radeon Graphics",
                "DriverVersion": "32.0.32015.14001",
                "DriverProviderName": "Advanced Micro Devices, Inc.",
                "DriverDate": "/Date(1793059200000)/",
                "DeviceClass": "DISPLAY",
            },
            {
                "DeviceName": "ASUS System Control Interface v3",
                "DriverVersion": "3.1.73.0",
                "DriverProviderName": "ASUS",
                "DriverDate": "/Date(1792281600000)/",
                "DeviceClass": "SYSTEM",
            },
            {
                "DeviceName": "MediaTek Wi-Fi 6E MT7922 (RZ616) 160MHz Wireless LAN Card",
                "DriverVersion": "3.4.2.1304",
                "DriverProviderName": "MediaTek, Inc.",
                "DriverDate": "/Date(1751155200000)/",
                "DeviceClass": "NET",
            },
        ],
        "power_schemes": {
            "active": "381b4222-f694-41f0-9685-ff5bb260df2e",
            "schemes": {
                "381b4222-f694-41f0-9685-ff5bb260df2e": {"name": "Balanced", "pbutton_ac": 1, "pbutton_dc": 1},
                "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c": {"name": "Turbo", "pbutton_ac": 1, "pbutton_dc": 1},
                "a1841308-3541-4fab-bc81-f71556f20b4a": {"name": "Silent", "pbutton_ac": 1, "pbutton_dc": 1},
                "27fa6203-3987-4dcc-918d-748559d549ec": {"name": "Performance", "pbutton_ac": 1, "pbutton_dc": 1},
            },
        },
        "processes": ["System", "sshd", "svchost", "explorer", "ArmouryCrateSE"],
        "process_details": [
            {"name": "System", "image": "System", "pid": 4, "session_name": "Services", "session_id": 0, "path": None, "mem_k": "148 K"},
            {"name": "sshd", "image": "sshd.exe", "pid": 1120, "session_name": "Services", "session_id": 0, "path": r"C:\Windows\System32\OpenSSH\sshd.exe", "mem_k": "9,412 K"},
            {"name": "svchost", "image": "svchost.exe", "pid": 1240, "session_name": "Services", "session_id": 0, "path": r"C:\Windows\System32\svchost.exe", "mem_k": "18,204 K"},
            {"name": "explorer", "image": "explorer.exe", "pid": 4200, "session_name": "Console", "session_id": 1, "path": r"C:\Windows\explorer.exe", "mem_k": "114,520 K"},
            {"name": "ArmouryCrateSE", "image": "ArmouryCrateSE.exe", "pid": 4800, "session_name": "Console", "session_id": 1, "path": r"C:\Program Files\WindowsApps\ArmouryCrateSE.exe", "mem_k": "86,400 K"},
        ],
        "launched_apps": [],
        "registry": {},
    }

    reg_set_value(state, "HKLM", ["HARDWARE", "DESCRIPTION", "System", "BIOS"], "SystemManufacturer", "ASUSTeK COMPUTER INC.")
    reg_set_value(state, "HKLM", ["HARDWARE", "DESCRIPTION", "System", "BIOS"], "SystemProductName", model)
    reg_set_value(state, "HKLM", ["HARDWARE", "DESCRIPTION", "System", "BIOS"], "BaseBoardProduct", board_prod)
    reg_set_value(state, "HKLM", ["HARDWARE", "DESCRIPTION", "System", "BIOS"], "SystemFamily", "ROG Ally")
    reg_set_value(state, "HKLM", ["HARDWARE", "DESCRIPTION", "System", "BIOS"], "BIOSVersion", bios_ver)
    reg_set_value(state, "HKLM", ["HARDWARE", "DESCRIPTION", "System", "BIOS"], "BIOSReleaseDate", bios_date)

    # Real Windows 11 25H2 retains ProductName="Windows 10 Home" for Win32 compat alongside Build 26200 + DisplayVersion="25H2"
    cv_key = ["SOFTWARE", "Microsoft", "Windows NT", "CurrentVersion"]
    reg_set_value(state, "HKLM", cv_key, "ProductName", "Windows 10 Home")
    reg_set_value(state, "HKLM", cv_key, "DisplayVersion", "25H2")
    reg_set_value(state, "HKLM", cv_key, "CurrentBuildNumber", "26200")
    reg_set_value(state, "HKLM", cv_key, "UBR", 9974)

    reg_set_value(state, "HKLM", ["SYSTEM", "CurrentControlSet", "Services", "sshd"], "Start", 2)
    reg_set_value(state, "HKLM", ["SYSTEM", "CurrentControlSet", "Services", "GamingServices"], "Start", 2)
    reg_set_value(state, "HKLM", ["SYSTEM", "CurrentControlSet", "Services", "GamingServices"], "Type", 528)
    reg_set_value(state, "HKLM", ["SYSTEM", "CurrentControlSet", "Services", "GamingServices"], "ErrorControl", 0)

    def_rtp = ["SOFTWARE", "Microsoft", "Windows Defender", "Real-Time Protection"]
    reg_set_value(state, "HKLM", def_rtp, "DisableRealtimeMonitoring", 0)
    reg_set_value(state, "HKLM", def_rtp, "DpaDisabled", 0)

    reg_set_value(state, "HKLM", ["SYSTEM", "CurrentControlSet", "Control", "Session Manager", "Power"], "HiberbootEnabled", hiberboot)
    reg_set_value(state, "HKLM", ["SYSTEM", "CurrentControlSet", "Control", "CI", "Policy"], "VerifiedAndReputablePolicyState", 0)

    gpu_cls = ["SYSTEM", "CurrentControlSet", "Control", "Class", "{4d36e968-e325-11ce-bfc1-08002be10318}", "0000"]
    reg_set_value(state, "HKLM", gpu_cls, "DriverDesc", "AMD Radeon Graphics")
    reg_set_value(state, "HKLM", gpu_cls, "ProviderName", "Advanced Micro Devices, Inc.")
    reg_set_value(state, "HKLM", gpu_cls, "DriverVersion", "32.0.32015.14001")
    reg_set_value(state, "HKLM", gpu_cls, "DriverDate", "10-27-2026")
    reg_set_value(state, "HKLM", gpu_cls, "DriverDateData", b"\x00\x80\x3e\x9a\x96\x63\xdb\x01")
    reg_set_value(state, "HKLM", gpu_cls, "InfSection", "ati2mtag_RDNA3")
    reg_set_value(state, "HKLM", gpu_cls, "MatchingDeviceId", r"pci\ven_1002&dev_15bf")
    reg_set_value(state, "HKLM", gpu_cls, "HardwareInformation.qwMemorySize", 8 * GIB, regtype=REG_QWORD)

    wifi_cls = ["SYSTEM", "CurrentControlSet", "Control", "Class", "{4d36e972-e325-11ce-bfc1-08002be10318}", "0001"]
    reg_set_value(state, "HKLM", wifi_cls, "DriverDesc", "MediaTek Wi-Fi 6E MT7922 (RZ616) 160MHz Wireless LAN Card")
    reg_set_value(state, "HKLM", wifi_cls, "ProviderName", "MediaTek, Inc.")
    reg_set_value(state, "HKLM", wifi_cls, "DriverVersion", "3.4.2.1304")
    reg_set_value(state, "HKLM", wifi_cls, "DriverDate", "06-29-2025")
    reg_set_value(state, "HKLM", wifi_cls, "DriverDateData", b"\x00\x40\x1a\x82\x20\xe8\xdb\x01")
    reg_set_value(state, "HKLM", wifi_cls, "LowPowerEnable", "0")
    reg_set_value(state, "HKLM", wifi_cls, "PreferredBand", "2")
    reg_set_value(state, "HKLM", wifi_cls, "RoamIndicateTh", "1")
    reg_set_value(state, "HKLM", wifi_cls, "NetCfgInstanceId", "{11111111-2222-3333-4444-555555555555}")

    run_key = ["Software", "Microsoft", "Windows", "CurrentVersion", "Run"]
    reg_set_value(state, "HKCU", run_key, "OneDrive", r'"C:\Users\Public\OneDrive.exe" /background')

    sa_key = ["Software", "Microsoft", "Windows", "CurrentVersion", "Explorer", "StartupApproved", "Run"]
    reg_set_value(state, "HKCU", sa_key, "MicrosoftEdgeAutoLaunch", bytes([3, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]))
    reg_set_value(state, "HKCU", sa_key, "OneDrive", bytes([2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0]))

    gb_key = ["Software", "Microsoft", "GameBar"]
    reg_set_value(state, "HKCU", gb_key, "UseNexusForGameBarEnabled", 1)
    reg_set_value(state, "HKCU", gb_key, "AutoGameModeEnabled", 1)
    reg_set_value(state, "HKCU", gb_key, "GamepadDoublePressIntervalMs", 1)

    gcs_key = ["System", "GameConfigStore"]
    reg_set_value(state, "HKCU", gcs_key, "GameDVR_Enabled", 0)
    reg_set_value(state, "HKCU", gcs_key, "GameDVR_FSEBehaviorMode", 2)

    return state


def _register_steam_in_registry(state: dict) -> None:
    # Real Steam client writes lowercase + forward-slash paths under HKCU, and ONLY InstallPath (no SteamPath) under HKLM\SOFTWARE\WOW6432Node\Valve\Steam
    reg_set_value(state, "HKCU", ["Software", "Valve", "Steam"], "SteamPath", "c:/program files (x86)/steam")
    reg_set_value(state, "HKCU", ["Software", "Valve", "Steam"], "SteamExe", "c:/program files (x86)/steam/steam.exe")
    reg_set_value(state, "HKLM", ["SOFTWARE", "WOW6432Node", "Valve", "Steam"], "InstallPath", r"C:\Program Files (x86)\Steam")


def _set_ludusavi_installed(enabled: bool, c_root: str) -> None:
    for link in ("/usr/local/bin/ludusavi", "/usr/local/bin/ludusavi.exe"):
        try:
            if os.path.lexists(link):
                os.unlink(link)
        except OSError:
            pass
        if enabled:
            os.symlink("/usr/local/lib/ally_sim/cli_shims.py", link)
    win_ludu = os.path.join(c_root, "Program Files", "Ludusavi", "ludusavi.exe")
    if enabled:
        _write_text(win_ludu, "#!/bin/sh\nexec /usr/local/bin/ludusavi \"$@\"\n", mode=0o755)
    elif os.path.exists(os.path.dirname(win_ludu)):
        shutil.rmtree(os.path.dirname(win_ludu), ignore_errors=True)


def initialize_appliance() -> None:
    profile = os.environ.get("ALLY_SIM_PROFILE", "fresh_rc72la").strip().lower()
    if profile not in SUPPORTED_PROFILES:
        raise SystemExit(
            f"Unsupported ALLY_SIM_PROFILE={profile!r}. Supported: {', '.join(SUPPORTED_PROFILES)}"
        )

    username = os.environ.get("ALLY_SIM_USER", "player").strip() or "player"
    hostname = socket.gethostname() or "ROG-ALLY-SIM"
    pw_entry = pwd.getpwnam(username)
    uid, gid, home_dir = pw_entry.pw_uid, pw_entry.pw_gid, pw_entry.pw_dir

    if os.path.exists(DRIVES_ROOT):
        shutil.rmtree(DRIVES_ROOT)
    os.makedirs(DRIVES_ROOT, exist_ok=True)
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)

    c_root = os.path.join(DRIVES_ROOT, "C")
    d_root = os.path.join(DRIVES_ROOT, "D")
    user_root = os.path.join(c_root, "Users", username)

    for rel in (
        "Windows/System32/OpenSSH",
        "Program Files/Python311",
        "Program Files/Python312",
        "Program Files (x86)",
        "ProgramData/ssh",
        "Users/Default",
        f"Users/{username}/Documents",
        f"Users/{username}/Downloads",
        f"Users/{username}/Pictures/Screenshots",
        f"Users/{username}/Saved Games",
        f"Users/{username}/AppData/Roaming",
        f"Users/{username}/AppData/Local/Microsoft/WindowsApps",
    ):
        os.makedirs(os.path.join(c_root, rel), exist_ok=True)

    _write_text(
        os.path.join(c_root, "Windows/System32/OpenSSH/sshd.exe"),
        "#!/bin/sh\nexit 0\n",
        mode=0o755,
    )
    _write_text(
        os.path.join(c_root, "Windows/explorer.exe"),
        "#!/bin/sh\nexit 0\n",
        mode=0o755,
    )
    for py_dir in ("Program Files/Python311", "Program Files/Python312"):
        py_sim_exe = os.path.join(c_root, py_dir, "python.exe")
        if not os.path.lexists(py_sim_exe):
            os.symlink("/usr/bin/python3", py_sim_exe)
    _write_bytes(os.path.join(user_root, "AppData/Local/Microsoft/WindowsApps/python.exe"), b"")

    # Standard Windows C:\Users\Default User -> C:\Users\Default NTFS directory junction
    _write_bytes(os.path.join(c_root, "Users/Default/NTUSER.DAT"), b"REGF-DEFAULT")
    default_user_link = os.path.join(c_root, "Users/Default User")
    if not os.path.lexists(default_user_link):
        os.symlink(os.path.join(c_root, "Users/Default"), default_user_link)

    _populate_acse_skeleton(c_root, user_root)

    hardened_win_sshd = (
        "Port 22\n"
        "PubkeyAuthentication yes\n"
        "PasswordAuthentication no\n"
        "KbdInteractiveAuthentication no\n"
        "PermitEmptyPasswords no\n"
        f'AllowUsers "{username}"\n'
        "MaxAuthTries 3\n"
        "LoginGraceTime 30\n"
        "ClientAliveInterval 60\n"
        "ClientAliveCountMax 3\n"
        "Subsystem sftp sftp-server.exe\n\n"
        "Match Group administrators\n"
        "  AuthorizedKeysFile __PROGRAMDATA__/ssh/administrators_authorized_keys\n"
    )
    _write_text(os.path.join(c_root, "ProgramData/ssh/sshd_config"), hardened_win_sshd)

    injected_key = os.environ.get("AUTHORIZED_PUBLIC_KEY", "").strip()
    auth_keys: list[str] = []
    if profile == "brownfield_rc72la":
        auth_keys.append(PREEXISTING_BROWNFIELD_PUBKEY)
    if injected_key and injected_key not in auth_keys:
        auth_keys.append(injected_key)

    keys_blob = ("\n".join(auth_keys) + "\n") if auth_keys else ""
    _write_text(os.path.join(c_root, "ProgramData/ssh/administrators_authorized_keys"), keys_blob, mode=0o600)

    ssh_dir = os.path.join(home_dir, ".ssh")
    os.makedirs(ssh_dir, exist_ok=True)
    _write_text(os.path.join(ssh_dir, "authorized_keys"), keys_blob, mode=0o600)
    ssh_env_lines = [
        f"USERNAME={username}",
        f"USERPROFILE=C:\\Users\\{username}",
        f"APPDATA=C:\\Users\\{username}\\AppData\\Roaming",
        f"LOCALAPPDATA=C:\\Users\\{username}\\AppData\\Local",
        "ProgramData=C:\\ProgramData",
        "ProgramFiles=C:\\Program Files",
        "SystemRoot=C:\\Windows",
        f"ALLY_SIM_PROFILE={profile}",
        f"ALLY_SIM_STATE={STATE_PATH}",
        f"ALLY_SIM_DRIVES={DRIVES_ROOT}",
        "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
    ]
    _write_text(os.path.join(ssh_dir, "environment"), "\n".join(ssh_env_lines) + "\n", mode=0o600)
    os.chmod(ssh_dir, 0o700)

    state = _base_state(profile, username, hostname)
    state["junctions"][r"c:\users\default user"] = r"C:\Users\Default"

    if profile == "fresh_rc72la":
        _set_ludusavi_installed(False, c_root)
        c_tot = 1906 * GIB
        c_free = 1650 * GIB
        state["volumes"] = {
            "C": {
                "letter": "C",
                "fs": "NTFS",
                "label": "OS",
                "total_bytes": c_tot,
                "free_bytes": c_free,
                "drive_type": 3,
                "health_status": "Healthy",
                "disk_number": 0,
            }
        }
        state["disks"] = [
            {
                "Number": 0,
                "DeviceId": "0",
                "FriendlyName": "WD PC SN740 SDDPTQE-2T00",
                "MediaType": "SSD",
                "BusType": "NVMe",
                "PartitionStyle": "GPT",
                "HealthStatus": "Healthy",
                "OperationalStatus": "Online",
                "Size": c_tot,
                "IsSystem": True,
                "IsBoot": True,
                "IsReadOnly": False,
            }
        ]
        state["partitions"] = _make_gpt_system_partitions(c_tot)

    elif profile == "brownfield_rc72la":
        os.makedirs(d_root, exist_ok=True)
        _set_ludusavi_installed(True, c_root)
        c_tot, c_free = 1906 * GIB, 420 * GIB
        d_tot, d_free = 512 * GIB, 380 * GIB
        state["volumes"] = {
            "C": {
                "letter": "C",
                "fs": "NTFS",
                "label": "OS",
                "total_bytes": c_tot,
                "free_bytes": c_free,
                "drive_type": 3,
                "health_status": "Healthy",
                "disk_number": 0,
            },
            "D": {
                "letter": "D",
                "fs": "exFAT",
                "label": "ALLY_SD",
                "total_bytes": d_tot,
                "free_bytes": d_free,
                "drive_type": 2,
                "health_status": "Healthy",
                "disk_number": 1,
            },
        }
        state["disks"] = [
            {
                "Number": 0,
                "DeviceId": "0",
                "FriendlyName": "WD PC SN740 SDDPTQE-2T00",
                "MediaType": "SSD",
                "BusType": "NVMe",
                "PartitionStyle": "GPT",
                "HealthStatus": "Healthy",
                "OperationalStatus": "Online",
                "Size": c_tot,
                "IsSystem": True,
                "IsBoot": True,
                "IsReadOnly": False,
            },
            {
                "Number": 1,
                "DeviceId": "1",
                "FriendlyName": "Realtek PCIE CardReader SDXC",
                "MediaType": "Unspecified",
                "BusType": "SCSI",
                "PartitionStyle": "MBR",
                "HealthStatus": "Healthy",
                "OperationalStatus": "Online",
                "Size": d_tot,
                "IsSystem": False,
                "IsBoot": False,
                "IsReadOnly": False,
            },
        ]
        state["partitions"] = _make_gpt_system_partitions(c_tot) + [
            {
                "DiskNumber": 1,
                "PartitionNumber": 1,
                "DriveLetter": "D",
                "Size": d_tot,
                "StartingOffset": 1 * MIB,
                "Type": "IFS",
                "WmiType": "Installable File System",
                "GptType": None,
                "IsBoot": False,
                "IsSystem": False,
                "IsOffline": False,
                "IsReadOnly": False,
            }
        ]

        _register_steam_in_registry(state)
        steam_c = os.path.join(c_root, "Program Files (x86)", "Steam")
        steam_d = os.path.join(d_root, "SteamLibrary")
        _write_bytes(os.path.join(steam_c, "steam.exe"), b"MZ-SIM-STEAM-EXE" * 32, mode=0o755)
        _write_text(
            os.path.join(steam_d, "libraryfolder.vdf"),
            '"libraryfolder"\n{\n\t"contentid"\t\t"0"\n\t"label"\t\t"ALLY_SD"\n}\n',
        )

        cp_exe = b"MZ-SIM-CYBERPUNK-2077" * 256
        cp_arc = b"CR2W-ARCHIVE-PLACEHOLDER" * 128
        _write_bytes(os.path.join(steam_c, "steamapps/common/Cyberpunk 2077/bin/x64/Cyberpunk2077.exe"), cp_exe)
        _write_bytes(os.path.join(steam_c, "steamapps/common/Cyberpunk 2077/archive/pc/mod/base_fixture.archive"), cp_arc)
        cp_bytes = len(cp_exe) + len(cp_arc)
        _write_acf(os.path.join(steam_c, "steamapps"), "1091500", "Cyberpunk 2077", "Cyberpunk 2077", cp_bytes, "16500123")

        sv_dll = b"MZ-SIM-STARDEW-VALLEY" * 128
        smapi_exe = b"MZ-SIM-SMAPI-LOADER" * 64
        mod_manifest = json.dumps(
            {
                "Name": "Console Commands",
                "Author": "SMAPI",
                "Version": "4.1.0",
                "UniqueID": "SMAPI.ConsoleCommands",
                "EntryDll": "ConsoleCommands.dll",
            },
            indent=2,
        ).encode("utf-8")
        mod_dll = b"MZ-SIM-CONSOLE-COMMANDS" * 32
        _write_bytes(os.path.join(steam_d, "steamapps/common/Stardew Valley/Stardew Valley.dll"), sv_dll)
        _write_bytes(os.path.join(steam_d, "steamapps/common/Stardew Valley/StardewModdingAPI.exe"), smapi_exe)
        _write_bytes(os.path.join(steam_d, "steamapps/common/Stardew Valley/Mods/ConsoleCommands/manifest.json"), mod_manifest)
        _write_bytes(os.path.join(steam_d, "steamapps/common/Stardew Valley/Mods/ConsoleCommands/ConsoleCommands.dll"), mod_dll)
        sv_bytes = len(sv_dll) + len(smapi_exe) + len(mod_manifest) + len(mod_dll)
        _write_acf(os.path.join(steam_d, "steamapps"), "413150", "Stardew Valley", "Stardew Valley", sv_bytes, "14200456")

        _write_libraryfolders_vdf(
            steam_c,
            [
                (r"C:\Program Files (x86)\Steam", "", {"1091500": cp_bytes}),
                (r"D:\SteamLibrary", "ALLY_SD", {"413150": sv_bytes}),
            ],
        )

        # Orphaned shader cache for uninstalled AppID 999888
        _write_bytes(
            os.path.join(steam_c, "steamapps/shadercache/999888/fozpipelinesv6/pipeline_cache.bin"),
            b"SHADER-CACHE-999888" * 256,
        )

        # Steam userdata localconfig.vdf (exact lowercase 'valve' hierarchy) + remotecache.vdf + controller layout
        _write_text(
            os.path.join(steam_c, "userdata/100001/config/localconfig.vdf"),
            (
                '"UserLocalConfigStore"\n'
                "{\n"
                '\t"Software"\n'
                "\t{\n"
                '\t\t"valve"\n'
                "\t\t{\n"
                '\t\t\t"Steam"\n'
                "\t\t\t{\n"
                '\t\t\t\t"apps"\n'
                "\t\t\t\t{\n"
                '\t\t\t\t\t"413150"\n'
                "\t\t\t\t\t{\n"
                '\t\t\t\t\t\t"LastPlayed"\t\t"1734735600"\n'
                '\t\t\t\t\t\t"Playtime"\t\t"120"\n'
                '\t\t\t\t\t\t"LaunchOptions"\t\t""\n'
                "\t\t\t\t\t}\n"
                "\t\t\t\t}\n"
                "\t\t\t}\n"
                "\t\t}\n"
                "\t}\n"
                "}\n"
            ),
        )
        _write_text(
            os.path.join(steam_c, "userdata/100001/413150/remotecache.vdf"),
            (
                '"413150"\n'
                "{\n"
                '\t"ChangeNumber"\t\t"12"\n'
                '\t"ostype"\t\t"20"\n'
                '\t"SimFarm_1001/SimFarm_1001"\n'
                "\t{\n"
                '\t\t"root"\t\t"0"\n'
                '\t\t"size"\t\t"512"\n'
                '\t\t"localtime"\t\t"1734735600"\n'
                '\t\t"time"\t\t"1734735600"\n'
                '\t\t"remotetime"\t\t"1734735600"\n'
                '\t\t"sha"\t\t"0123456789abcdef0123456789abcdef01234567"\n'
                '\t\t"syncstate"\t\t"1"\n'
                '\t\t"persiststate"\t\t"0"\n'
                '\t\t"platformstosync2"\t\t"-1"\n'
                "\t}\n"
                "}\n"
            ),
        )
        _write_text(
            os.path.join(steam_c, "userdata/100001/config/controller_configs/stardew_layout.vdf"),
            '"controller_mappings"\n{\n\t"title"\t\t"Handheld Gamepad"\n}\n',
        )

        # XboxGames on C:
        _write_bytes(os.path.join(c_root, "XboxGames/Halo Infinite/Content/HaloInfinite.exe"), b"MZ-HALO-INFINITE" * 128)

        # Anti-cheat game fixture via Epic manifest + EasyAntiCheat binary marker
        genshin_dir = os.path.join(c_root, "Program Files/Epic Games/Genshin Impact")
        _write_bytes(os.path.join(genshin_dir, "GenshinImpact.exe"), b"MZ-GENSHIN" * 128)
        _write_bytes(os.path.join(genshin_dir, "EasyAntiCheat/EasyAntiCheat_EOS.exe"), b"MZ-EAC" * 64)
        _write_text(
            os.path.join(c_root, "ProgramData/Epic/EpicGamesLauncher/Data/Manifests/genshin.item"),
            json.dumps(
                {
                    "FormatVersion": 0,
                    "AppName": "GenshinImpact",
                    "DisplayName": "Genshin Impact",
                    "InstallLocation": r"C:\Program Files\Epic Games\Genshin Impact",
                    "InstallSize": 3072,
                },
                indent=2,
            ),
        )

        # Local PC game saves
        _write_text(
            os.path.join(user_root, "AppData/Roaming/StardewValley/Saves/SimFarm_1001/SimFarm_1001"),
            "<SaveGame><player><name>Farmer</name></player></SaveGame>\n",
        )
        _write_text(
            os.path.join(user_root, "AppData/Roaming/StardewValley/Saves/SimFarm_1001/SaveGameInfo"),
            "<Farmer><name>Farmer</name></Farmer>\n",
        )
        _write_bytes(
            os.path.join(user_root, "Saved Games/CD Projekt Red/Cyberpunk 2077/ManualSave-0/sav.dat"),
            b"CSAV-CYBERPUNK-SAVE" * 64,
        )

        # EmuDeck settings.ps1 (with real UTF-8 BOM + double-quoted paths) & rootless ES-DE es_settings.xml under %APPDATA%
        settings_ps1_body = (
            "# EmuDeck Windows Settings\n"
            '$emulationPath = "D:\\Emulation"\n'
            '$romsPath = "D:\\Emulation\\roms"\n'
            '$toolsPath = "D:\\Emulation\\tools"\n'
            '$biosPath = "D:\\Emulation\\bios"\n'
            '$savesPath = "D:\\Emulation\\saves"\n'
            '$storagePath = "D:\\Emulation\\storage"\n'
        )
        _write_bytes(
            os.path.join(user_root, "AppData/Roaming/EmuDeck/settings.ps1"),
            b"\xef\xbb\xbf" + settings_ps1_body.encode("utf-8"),
        )
        _write_bytes(
            os.path.join(user_root, "AppData/Roaming/EmuDeck/EmulationStation-DE/ES-DE.exe"),
            b"MZ-ES-DE" * 64,
            mode=0o755,
        )
        _write_text(
            os.path.join(user_root, "AppData/Roaming/EmuDeck/EmulationStation-DE/ES-DE/settings/es_settings.xml"),
            (
                '<?xml version="1.0"?>\n'
                '<bool name=" FirstRun" value="false" />\n'
                '<int name="ScreenSaverTime" value="300000" />\n'
                '<string name="ROMDirectory" value="D:\\Emulation\\roms" />\n'
            ),
        )

        # EmuDeck C: (NTFS) -> D: (exFAT) NTFS junction fixture
        d_junc_target = os.path.join(d_root, "Emulation/saves/supermodel/saves")
        os.makedirs(d_junc_target, exist_ok=True)
        c_emu_junc_parent = os.path.join(user_root, "AppData/Roaming/EmuDeck/Emulators/Supermodel")
        os.makedirs(c_emu_junc_parent, exist_ok=True)
        c_emu_junc = os.path.join(c_emu_junc_parent, "saves")
        if not os.path.lexists(c_emu_junc):
            os.symlink(d_junc_target, c_emu_junc)
        state["junctions"][f"c:\\users\\{username.lower()}\\appdata\\roaming\\emudeck\\emulators\\supermodel\\saves"] = (
            r"D:\Emulation\saves\supermodel\saves"
        )

        _write_bytes(os.path.join(d_root, "Emulation/roms/snes/chrono_trigger.sfc"), b"SNES-ROM-DATA" * 128)
        _write_text(
            os.path.join(d_root, "Emulation/roms/snes/gamelist.xml"),
            '<?xml version="1.0"?>\n<gameList>\n  <game><path>./chrono_trigger.sfc</path><name>Chrono Trigger</name></game>\n</gameList>\n',
        )
        _write_bytes(os.path.join(d_root, "Emulation/roms/gba/minish_cap.gba"), b"GBA-ROM-DATA" * 128)
        _write_bytes(os.path.join(d_root, "Emulation/saves/retroarch/saves/chrono_trigger.srm"), b"SRAM-MAIN" * 64)
        _write_bytes(
            os.path.join(
                d_root,
                "Emulation/saves/retroarch/saves/chrono_trigger.sync-conflict-20261201-093000-SIMNODE.srm",
            ),
            b"SRAM-CONFLICT" * 64,
        )

        # Moonlight (Qt QSettings: DWORD numerics + REG_SZ boolean strings) + chiaki-ng + Xbox App
        _write_bytes(
            os.path.join(c_root, "Program Files/Moonlight Game Streaming/Moonlight.exe"),
            b"MZ-MOONLIGHT" * 64,
            mode=0o755,
        )
        ml_key = ["Software", "Moonlight Game Streaming Project", "Moonlight"]
        reg_set_value(state, "HKCU", ml_key, "fps", 120)
        reg_set_value(state, "HKCU", ml_key, "bitrate", 40000)
        reg_set_value(state, "HKCU", ml_key, "width", 1920)
        reg_set_value(state, "HKCU", ml_key, "height", 1080)
        reg_set_value(state, "HKCU", ml_key, "vsync", "true")
        reg_set_value(state, "HKCU", ml_key, "framepacing", "true")
        reg_set_value(state, "HKCU", ml_key, "gameopts", "true")

        _write_bytes(
            os.path.join(c_root, "Program Files/chiaki-ng/chiaki.exe"),
            b"MZ-CHIAKI-NG" * 64,
            mode=0o755,
        )
        _write_text(os.path.join(user_root, "AppData/Roaming/chiaki-ng/chiaki.conf"), "[General]\nconfigured=true\n")
        _write_text(
            os.path.join(user_root, "AppData/Local/Packages/Microsoft.GamingApp_8wekyb3d8bbwe/AppxManifest.xml"),
            "<Package />\n",
        )

    elif profile == "dual_ntfs_rc72la":
        os.makedirs(d_root, exist_ok=True)
        _set_ludusavi_installed(False, c_root)
        c_tot, c_free = 1906 * GIB, 900 * GIB
        d_tot, d_free = 1024 * GIB, 780 * GIB
        state["volumes"] = {
            "C": {
                "letter": "C",
                "fs": "NTFS",
                "label": "OS",
                "total_bytes": c_tot,
                "free_bytes": c_free,
                "drive_type": 3,
                "health_status": "Healthy",
                "disk_number": 0,
            },
            "D": {
                "letter": "D",
                "fs": "NTFS",
                "label": "SECOND_NVME",
                "total_bytes": d_tot,
                "free_bytes": d_free,
                "drive_type": 3,
                "health_status": "Healthy",
                "disk_number": 1,
            },
        }
        state["disks"] = [
            {
                "Number": 0,
                "DeviceId": "0",
                "FriendlyName": "WD PC SN740 SDDPTQE-2T00",
                "MediaType": "SSD",
                "BusType": "NVMe",
                "PartitionStyle": "GPT",
                "HealthStatus": "Healthy",
                "OperationalStatus": "Online",
                "Size": c_tot,
                "IsSystem": True,
                "IsBoot": True,
                "IsReadOnly": False,
            },
            {
                "Number": 1,
                "DeviceId": "1",
                "FriendlyName": "Samsung 990 PRO 1TB",
                "MediaType": "SSD",
                "BusType": "NVMe",
                "PartitionStyle": "GPT",
                "HealthStatus": "Healthy",
                "OperationalStatus": "Online",
                "Size": d_tot,
                "IsSystem": False,
                "IsBoot": False,
                "IsReadOnly": False,
            },
        ]
        state["partitions"] = _make_gpt_system_partitions(c_tot) + [
            {
                "DiskNumber": 1,
                "PartitionNumber": 1,
                "DriveLetter": "D",
                "Size": d_tot,
                "StartingOffset": 1 * MIB,
                "Type": "Basic",
                "WmiType": "GPT: Basic Data",
                "GptType": "{ebd0a0a2-b9e5-4433-87c0-68b6b72699c7}",
                "IsBoot": False,
                "IsSystem": False,
                "IsOffline": False,
                "IsReadOnly": False,
            }
        ]

        _register_steam_in_registry(state)
        steam_c = os.path.join(c_root, "Program Files (x86)", "Steam")
        steam_d = os.path.join(d_root, "SteamLibrary")
        _write_bytes(os.path.join(steam_c, "steam.exe"), b"MZ-SIM-STEAM-EXE" * 32, mode=0o755)
        _write_text(
            os.path.join(steam_d, "libraryfolder.vdf"),
            '"libraryfolder"\n{\n\t"contentid"\t\t"0"\n\t"label"\t\t"SECOND_NVME"\n}\n',
        )

        balatro_exe = b"MZ-SIM-BALATRO" * 128
        _write_bytes(os.path.join(steam_c, "steamapps/common/Balatro/Balatro.exe"), balatro_exe)
        _write_acf(os.path.join(steam_c, "steamapps"), "2379780", "Balatro", "Balatro", len(balatro_exe), "15800111")

        hk_exe = b"MZ-SIM-HOLLOW-KNIGHT" * 128
        _write_bytes(os.path.join(steam_d, "steamapps/common/Hollow Knight/hollow_knight.exe"), hk_exe)
        _write_acf(os.path.join(steam_d, "steamapps"), "367520", "Hollow Knight", "Hollow Knight", len(hk_exe), "11200222")

        _write_libraryfolders_vdf(
            steam_c,
            [
                (r"C:\Program Files (x86)\Steam", "", {"2379780": len(balatro_exe)}),
                (r"D:\SteamLibrary", "SECOND_NVME", {"367520": len(hk_exe)}),
            ],
        )

        # Primary and secondary NTFS XboxGames roots
        _write_bytes(os.path.join(c_root, "XboxGames/Forza Horizon 5/Content/ForzaHorizon5.exe"), b"MZ-FH5" * 128)
        _write_bytes(os.path.join(d_root, "XboxGames/Sea of Thieves/Content/SoTGame.exe"), b"MZ-SOT" * 128)

    elif profile == "thermal_rc71l":
        os.makedirs(d_root, exist_ok=True)
        _set_ludusavi_installed(False, c_root)
        c_tot, c_free = 512 * GIB, 180 * GIB
        d_tot, d_free = 512 * GIB, 460 * GIB
        state["volumes"] = {
            "C": {
                "letter": "C",
                "fs": "NTFS",
                "label": "OS",
                "total_bytes": c_tot,
                "free_bytes": c_free,
                "drive_type": 3,
                "health_status": "Healthy",
                "disk_number": 0,
            },
            "D": {
                "letter": "D",
                "fs": "exFAT",
                "label": "ALLY_MICROSD",
                "total_bytes": d_tot,
                "free_bytes": d_free,
                "drive_type": 2,
                "health_status": "Healthy",
                "disk_number": 1,
            },
        }
        state["disks"] = [
            {
                "Number": 0,
                "DeviceId": "0",
                "FriendlyName": "Micron 2400 MTFDKBA512QFM",
                "MediaType": "SSD",
                "BusType": "NVMe",
                "PartitionStyle": "GPT",
                "HealthStatus": "Healthy",
                "OperationalStatus": "Online",
                "Size": c_tot,
                "IsSystem": True,
                "IsBoot": True,
                "IsReadOnly": False,
            },
            {
                "Number": 1,
                "DeviceId": "1",
                "FriendlyName": "Genesys Logic SDXC CardReader",
                "MediaType": "Unspecified",
                "BusType": "SCSI",
                "PartitionStyle": "MBR",
                "HealthStatus": "Healthy",
                "OperationalStatus": "Online",
                "Size": d_tot,
                "IsSystem": False,
                "IsBoot": False,
                "IsReadOnly": False,
            },
        ]
        state["partitions"] = _make_gpt_system_partitions(c_tot) + [
            {
                "DiskNumber": 1,
                "PartitionNumber": 1,
                "DriveLetter": "D",
                "Size": d_tot,
                "StartingOffset": 1 * MIB,
                "Type": "IFS",
                "WmiType": "Installable File System",
                "GptType": None,
                "IsBoot": False,
                "IsSystem": False,
                "IsOffline": False,
                "IsReadOnly": False,
            }
        ]

        _register_steam_in_registry(state)
        steam_c = os.path.join(c_root, "Program Files (x86)", "Steam")
        _write_bytes(os.path.join(steam_c, "steam.exe"), b"MZ-SIM-STEAM-EXE" * 32, mode=0o755)

        sv_dll = b"MZ-SIM-STARDEW-RC71L" * 128
        _write_bytes(os.path.join(steam_c, "steamapps/common/Stardew Valley/Stardew Valley.dll"), sv_dll)
        _write_acf(os.path.join(steam_c, "steamapps"), "413150", "Stardew Valley", "Stardew Valley", len(sv_dll), "14200456")

        # 25 GiB SizeOnDisk manifest to exercise >20 GiB exFAT thermal sustained-write advisory on RC71L
        large_reported_bytes = 25 * GIB
        _write_bytes(
            os.path.join(steam_c, "steamapps/common/Cyberpunk 2077/bin/x64/Cyberpunk2077.exe"),
            b"MZ-SIM-CP2077-RC71L" * 128,
        )
        _write_acf(
            os.path.join(steam_c, "steamapps"),
            "1091500",
            "Cyberpunk 2077",
            "Cyberpunk 2077",
            large_reported_bytes,
            "16500123",
        )

        _write_libraryfolders_vdf(
            steam_c,
            [(r"C:\Program Files (x86)\Steam", "", {"413150": len(sv_dll), "1091500": large_reported_bytes})],
        )

    save_state(state)

    _chown_tree(DRIVES_ROOT, uid, gid)
    _chown_tree(os.path.dirname(STATE_PATH), uid, gid)
    _chown_tree(ssh_dir, uid, gid)
    os.chmod(os.path.dirname(STATE_PATH), stat.S_IRWXU | stat.S_IRWXG | stat.S_IROTH | stat.S_IXOTH)


if __name__ == "__main__":
    initialize_appliance()
