"""Single-round-trip overview snapshot and strictly read-only handheld diagnostics."""

from __future__ import annotations

import contextlib
import json
from typing import Any

from ..discovery.handheld_profiles import classify_handheld_profile
from ..discovery.hardware import HardwareProfile, classify_handheld_model
from ..discovery.installed_games import INSTALLED_GAMES_REMOTE_SNIPPET
from ..discovery.paths import (
    DISCOVER_ENVIRONMENT_REMOTE_SNIPPET,
    DiscoveredEnvironment,
    choose_backup_root,
)
from ..safety import SafetyViolationError, assert_safe_windows_target
from ..transport.base import HandheldTransport
from .capabilities import PROBE_CAPABILITIES_REMOTE_SNIPPET, inspect_capabilities
from .mods.discovery import classify_moddable_games
from .presets import PRESET_DEFINITIONS
from .streaming import DETECT_STREAMING_REMOTE_SNIPPET, STREAMING_OPTIONS

_BATCHED_OVERVIEW_PAYLOAD = (
    DISCOVER_ENVIRONMENT_REMOTE_SNIPPET
    + INSTALLED_GAMES_REMOTE_SNIPPET
    + "\nimport glob, shutil\n"
    + DETECT_STREAMING_REMOTE_SNIPPET
    + "\n"
    + PROBE_CAPABILITIES_REMOTE_SNIPPET
    + r"""

def _reg_str(hive, subkey, name):
    if not winreg:
        return ""
    try:
        with winreg.OpenKey(hive, subkey) as k:
            val, _ = winreg.QueryValueEx(k, name)
            if isinstance(val, (list, tuple)):
                return " / ".join(str(x).strip() for x in val if str(x).strip())
            return str(val or "").strip()
    except OSError:
        return ""

def _reg_int(hive, subkey, name):
    if not winreg:
        return None
    try:
        with winreg.OpenKey(hive, subkey) as k:
            val, _ = winreg.QueryValueEx(k, name)
            return int(val)
    except (OSError, TypeError, ValueError):
        return None

# Windows' own names for these numbers. Get-PhysicalDisk would say them itself, but loading it takes a whole second.
_DISK_KINDS = {3: "HDD", 4: "SSD", 5: "SCM"}
_DISK_HEALTH = {0: "Healthy", 1: "Warning", 2: "Unhealthy"}

def ask_for_disk_health():
    ps_disk = (
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        "$ProgressPreference = 'SilentlyContinue'; "
        "Get-CimInstance -Namespace root/Microsoft/Windows/Storage -ClassName MSFT_PhysicalDisk -ErrorAction SilentlyContinue "
        "| Select-Object FriendlyName, MediaType, HealthStatus | ConvertTo-Json -Compress"
    )
    raw = subprocess.check_output(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_disk],
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=6,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    found = json.loads(raw) if raw and raw.strip() else []
    return [
        {
            "name": str(d.get("FriendlyName") or "Disk").strip(),
            "media_type": _DISK_KINDS.get(d.get("MediaType"), "Unspecified"),
            "health_status": _DISK_HEALTH.get(d.get("HealthStatus"), "Unknown"),
        }
        for d in (found if isinstance(found, list) else [found])
    ]

def probe_hardware_and_diagnostics():
    mfg = _reg_str(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS", "SystemManufacturer") if winreg else ""
    model = _reg_str(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS", "SystemProductName") if winreg else ""
    family = _reg_str(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS", "SystemFamily") if winreg else ""
    baseboard = _reg_str(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS", "BaseBoardProduct") if winreg else ""
    bios_ver = _reg_str(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS", "BIOSVersion") if winreg else ""
    bios_date = _reg_str(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\BIOS", "BIOSReleaseDate") if winreg else ""

    os_caption = _reg_str(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "ProductName") if winreg else ""
    os_build = _reg_str(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "CurrentBuildNumber") if winreg else ""
    try:
        if os_build and int(os_build) >= 22000 and "Windows 10" in os_caption:
            os_caption = os_caption.replace("Windows 10", "Windows 11")
    except ValueError:
        pass

    ram_gb = 0.0
    installed_ram_gb = 0
    battery_pct = None
    on_ac = None
    is_admin = False

    if os.name == "nt" and hasattr(ctypes, "windll"):
        try:
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", wintypes.DWORD),
                    ("dwMemoryLoad", wintypes.DWORD),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            mem = MEMORYSTATUSEX()
            mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem)):
                ram_gb = round(float(mem.ullTotalPhys) / (1024.0 ** 3), 1)
        except Exception:
            pass

        # Handhelds lend part of their memory to graphics, so Windows reports less than what is fitted.
        try:
            fitted_kb = ctypes.c_ulonglong(0)
            if ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(fitted_kb)):
                installed_ram_gb = round(fitted_kb.value / (1024.0 ** 2))
        except Exception:
            pass

        try:
            class SYSTEM_POWER_STATUS(ctypes.Structure):
                _fields_ = [
                    ("ACLineStatus", ctypes.c_ubyte),
                    ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte),
                    ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", wintypes.DWORD),
                    ("BatteryFullLifeTime", wintypes.DWORD),
                ]
            pwr = SYSTEM_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(pwr)):
                if pwr.BatteryFlag != 128 and pwr.BatteryLifePercent <= 100:
                    battery_pct = int(pwr.BatteryLifePercent)
                if pwr.ACLineStatus in (0, 1):
                    on_ac = bool(pwr.ACLineStatus == 1)
        except Exception:
            pass

        try:
            is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            is_admin = False

    sshd_state = ally_service_state("sshd")
    sshd_start_num = _reg_int(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Services\sshd", "Start") if winreg else None
    start_map = {2: "Automatic", 3: "Manual", 4: "Disabled"}
    if sshd_state == "Not installed" or sshd_start_num is None:
        sshd_status = "Not installed"
        sshd_start_type = "N/A"
    else:
        sshd_status = sshd_state
        sshd_start_type = start_map.get(sshd_start_num, str(sshd_start_num))

    def_state = ally_service_state("WinDefend")
    defender_enabled = True if def_state == "Running" else (False if def_state == "Stopped" else None)
    rt_disabled = _reg_int(
        winreg.HKEY_LOCAL_MACHINE,
        r"SOFTWARE\Microsoft\Windows Defender\Real-Time Protection",
        "DisableRealtimeMonitoring",
    ) if winreg else None
    realtime_protection = (rt_disabled != 1) if (rt_disabled is not None or defender_enabled is True) else defender_enabled

    hiberboot = _reg_int(
        winreg.HKEY_LOCAL_MACHINE,
        r"SYSTEM\CurrentControlSet\Control\Session Manager\Power",
        "HiberbootEnabled",
    ) if winreg else None
    fast_startup_enabled = (hiberboot == 1) if hiberboot is not None else None

    sac_val = _reg_int(
        winreg.HKEY_LOCAL_MACHINE,
        r"SYSTEM\CurrentControlSet\Control\CI\Policy",
        "VerifiedAndReputablePolicyState",
    ) if winreg else None
    sac_map = {0: "off", 1: "enforced", 2: "evaluation"}
    smart_app_control = sac_map.get(sac_val, "unknown")

    gpu_name = ""
    gpu_ver = ""
    gpu_provider = ""
    if winreg:
        cls_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, cls_path) as ck:
                adapters = []
                idx = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(ck, idx)
                        idx += 1
                        if not sub_name.isdigit():
                            continue
                        sub_full = cls_path + "\\" + sub_name
                        desc = _reg_str(winreg.HKEY_LOCAL_MACHINE, sub_full, "DriverDesc")
                        prov = _reg_str(winreg.HKEY_LOCAL_MACHINE, sub_full, "ProviderName")
                        ver = _reg_str(winreg.HKEY_LOCAL_MACHINE, sub_full, "DriverVersion")
                        if desc or prov:
                            adapters.append((desc, prov, ver))
                    except OSError:
                        break
                if adapters:
                    non_basic = [
                        a for a in adapters
                        if a[1].lower() != "microsoft" and "basic display" not in a[0].lower()
                    ]
                    chosen_gpu = non_basic[0] if non_basic else adapters[0]
                    gpu_name, gpu_provider, gpu_ver = chosen_gpu
        except OSError:
            pass
    if not gpu_name and not gpu_ver:
        try:
            ps_vc = (
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "$ProgressPreference = 'SilentlyContinue'; "
                "Get-CimInstance Win32_VideoController -ErrorAction SilentlyContinue "
                "| Select-Object Name, DriverVersion, AdapterCompatibility | ConvertTo-Json -Compress"
            )
            vc_raw = subprocess.check_output(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_vc],
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=6,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            if vc_raw and vc_raw.strip():
                vc_obj = json.loads(vc_raw)
                if isinstance(vc_obj, dict):
                    vc_obj = [vc_obj]
                non_basic_vc = [
                    v for v in vc_obj
                    if isinstance(v, dict)
                    and str(v.get("AdapterCompatibility") or "").strip().lower() != "microsoft"
                    and "basic display" not in str(v.get("Name") or "").lower()
                ]
                chosen_vc = non_basic_vc[0] if non_basic_vc else (vc_obj[0] if vc_obj else {})
                if isinstance(chosen_vc, dict):
                    gpu_name = str(chosen_vc.get("Name") or "").strip()
                    gpu_ver = str(chosen_vc.get("DriverVersion") or "").strip()
                    gpu_provider = str(chosen_vc.get("AdapterCompatibility") or "").strip()
        except Exception:
            pass

    wifi_desc = ""
    if winreg:
        net_cls_path = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e972-e325-11ce-bfc1-08002be10318}"
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, net_cls_path) as nk:
                net_descs = []
                nidx = 0
                while True:
                    try:
                        nsub = winreg.EnumKey(nk, nidx)
                        nidx += 1
                        if not nsub.isdigit():
                            continue
                        ndesc = _reg_str(winreg.HKEY_LOCAL_MACHINE, net_cls_path + "\\" + nsub, "DriverDesc")
                        if ndesc:
                            net_descs.append(ndesc)
                    except OSError:
                        break
                if net_descs:
                    wifi_matches = [
                        d for d in net_descs
                        if any(tok in d.lower() for tok in ("wi-fi", "wireless", "wlan", "802.11"))
                    ]
                    if wifi_matches:
                        wifi_desc = wifi_matches[0]
        except OSError:
            pass

    schemes = []
    all_hibernate = False
    all_rtcwake_off = False
    dc_cur_idx = ""
    try:
        lraw = subprocess.check_output(
            ["powercfg", "/list"],
            text=True,
            errors="replace",
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        for m in re.finditer(r"([0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})", lraw):
            g = m.group(1).lower()
            if g not in schemes:
                schemes.append(g)
        if schemes:
            scheme_ok = True
            rtc_ok = True
            for g in schemes:
                qraw = subprocess.check_output(
                    ["powercfg", "/qh", g, "SUB_BUTTONS", "PBUTTONACTION"],
                    text=True,
                    errors="replace",
                    timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                hex_vals = re.findall(r"0x([0-9a-fA-F]{8})", qraw)
                if len(hex_vals) >= 2:
                    ac_v = int(hex_vals[-2], 16)
                    dc_v = int(hex_vals[-1], 16)
                    if not dc_cur_idx:
                        dc_cur_idx = "0x" + hex_vals[-1].lower()
                    if ac_v != 2 or dc_v != 2:
                        scheme_ok = False
                else:
                    scheme_ok = False
                try:
                    rtc_raw = subprocess.check_output(
                        [
                            "powercfg",
                            "/qh",
                            g,
                            "238c9fa8-0aad-41ed-83f4-97be242c8f20",
                            "bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d",
                        ],
                        text=True,
                        errors="replace",
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    rtc_vals = re.findall(r"0x([0-9a-fA-F]{8})", rtc_raw)
                    if len(rtc_vals) >= 2:
                        if int(rtc_vals[-1], 16) != 0:
                            rtc_ok = False
                    else:
                        rtc_ok = False
                except Exception:
                    rtc_ok = False
            all_hibernate = scheme_ok
            all_rtcwake_off = rtc_ok
    except Exception:
        pass

    has_backup = False
    if user_profile:
        has_backup = os.path.isfile(os.path.join(user_profile, ".ally-companion", "preset_backup.json"))

    return {
        "hardware": {
            "manufacturer": mfg,
            "model": model,
            "system_family": family,
            "baseboard_product": baseboard,
            "total_ram_gb": ram_gb,
            "os_caption": os_caption,
            "os_build": os_build,
        },
        "system": {
            "installed_ram_gb": installed_ram_gb,
            "battery_percent": battery_pct,
            "on_ac": on_ac,
            "defender_enabled": defender_enabled,
            "realtime_protection": realtime_protection,
            "fast_startup_enabled": fast_startup_enabled,
            "all_schemes_hibernate": all_hibernate,
            "sshd_status": sshd_status,
            "sshd_start_type": sshd_start_type,
            "is_admin": is_admin,
            "bios_version": bios_ver,
            "bios_release_date": bios_date,
            "gpu_name": gpu_name,
            "gpu_driver_version": gpu_ver,
            "gpu_driver_provider": gpu_provider,
            **({"wifi_adapter": wifi_desc} if wifi_desc else {}),
            "smart_app_control": smart_app_control,
        },
        "presets_current": {
            "is_admin": is_admin,
            "fast_startup_enabled": bool(fast_startup_enabled),
            "all_schemes_hibernate": all_hibernate,
            "bag_safe_wake_guard_enabled": all_rtcwake_off,
            "has_backup": has_backup,
            "scheme_count": len(schemes),
            "dc_power_button_index": dc_cur_idx,
        },
    }

# The hardware checks mostly wait on Windows tools, so the game folders are read at the same time.
from concurrent.futures import ThreadPoolExecutor
with ThreadPoolExecutor(max_workers=3) as _pool:
    _disk_job = _pool.submit(ask_for_disk_health)
    _diag_job = _pool.submit(probe_hardware_and_diagnostics)
    _games_job = _pool.submit(lambda: scan_installed_games(libs, xbox_roots, vols))
    _diag = _diag_job.result()
    _games = _games_job.result()
    try:
        _diag["system"]["disk_health"] = _disk_job.result()
    except Exception:
        _diag["system"]["disk_health"] = []
print(json.dumps({
    "hardware": _diag["hardware"],
    "environment": {
        "username": os.environ.get("USERNAME", ""),
        "user_profile": user_profile,
        "steam_path": steam_path,
        "steam_libraries": libs,
        "xbox_roots": xbox_roots,
        "epic_roots": epic_roots,
        "gog_roots": gog_roots,
        "emulation_roots": emu_roots,
        "volumes": vols,
    },
    "system": _diag["system"],
    "presets_current": _diag["presets_current"],
    "games": _games,
    "streaming_detected": probe_streaming_apps(),
    "capabilities_probe": probe_capabilities_state(libs, emu_roots, vols),
}))
"""
)


def _is_generic_microsoft_display_driver(provider: str, gpu_name: str) -> bool:
    prov_low = (provider or "").strip().lower()
    name_low = (gpu_name or "").strip().lower()
    if "basic display" in name_low:
        return True
    return bool(prov_low == "microsoft" or prov_low.startswith("microsoft "))


# With this much room left, no space warning is needed, however large the drive is.
LOW_SPACE_CEILING_BYTES = 64 * 1024**3


def collect_overview_snapshot(
    transport: HandheldTransport,
    *,
    preferred_data_root: str = "",
    user_excluded: list[str] | None = None,
    config: Any = None,
    mode_hint: str = "",
    timeout: int = 30,
    preferred_min_total_gib: float = 32.0,
    min_free_gib: float = 5.0,
    low_space_warn_fraction: float = 0.10,
) -> dict[str, Any]:
    """Collect hardware, storage, games, presets, streaming, and read-only health in a single round-trip.

    Args:
        transport: Active handheld transport (SSH or local Windows).
        preferred_data_root: Optional user-configured backup root path.
        user_excluded: Optional game names or IDs hidden in mod preferences.
        mode_hint: Optional ``"local_handheld"`` or ``"remote_ssh"`` override for diagnostic framing.
        timeout: Subprocess execution timeout in seconds for the batched read-only probe.
        preferred_min_total_gib: Minimum drive capacity in GiB preferred over small USB sticks for backup_root.
        min_free_gib: Minimum free space in GiB required when auto-selecting a secondary backup drive.
        low_space_warn_fraction: Free-space ratio below which a drive with under 64 GiB left gets a warning.
    """
    effective_mode = (mode_hint or getattr(transport, "mode_name", "") or "remote_ssh").strip()
    eff_data_root = preferred_data_root
    if not eff_data_root and config is not None:
        eff_data_root = str(
            config.get("data_root", "") if isinstance(config, dict) else getattr(config, "data_root", "") or ""
        ).strip()
    eff_excluded = user_excluded
    if eff_excluded is None and config is not None:
        raw_ex = config.get("excluded_games") if isinstance(config, dict) else getattr(config, "excluded_games", None)
        if isinstance(raw_ex, list):
            eff_excluded = raw_ex
    custom_targets: list[dict[str, Any]] | None = None
    raw_custom_emu = str(getattr(transport, "_ally_custom_emulation_root", "") or "").strip()
    if config is not None:
        raw_ct = (
            config.get("custom_mod_targets")
            if isinstance(config, dict)
            else getattr(config, "custom_mod_targets", None)
        )
        if isinstance(raw_ct, list):
            custom_targets = raw_ct
        cfg_emu = (
            config.get("custom_emulation_root")
            if isinstance(config, dict)
            else getattr(config, "custom_emulation_root", "")
        )
        if str(cfg_emu or "").strip():
            raw_custom_emu = str(cfg_emu).strip()

    safe_custom_emu = ""
    if raw_custom_emu:
        with contextlib.suppress(SafetyViolationError):
            safe_custom_emu = assert_safe_windows_target(raw_custom_emu)

    payload_script = (
        f"_ALLY_CUSTOM_EMU_ROOT = {json.dumps(safe_custom_emu)}\n" + _BATCHED_OVERVIEW_PAYLOAD
        if safe_custom_emu
        else _BATCHED_OVERVIEW_PAYLOAD
    )
    res = transport.run_python(payload_script, timeout=timeout)

    raw: dict[str, Any] = {}
    if res.ok and res.stdout.strip():
        try:
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                raw = parsed
        except json.JSONDecodeError:
            raw = {}

    hw_raw = raw.get("hardware") if isinstance(raw.get("hardware"), dict) else {}
    sys_raw_init = raw.get("system") if isinstance(raw.get("system"), dict) else {}
    mfg = str(hw_raw.get("manufacturer") or "").strip()
    model = str(hw_raw.get("model") or "").strip()
    family = str(hw_raw.get("system_family") or "").strip()
    baseboard = str(hw_raw.get("baseboard_product") or "").strip()
    ram_gb_val = round(float(hw_raw.get("total_ram_gb") or 0.0), 1)
    handheld_prof = classify_handheld_profile(
        mfg,
        model,
        baseboard_product=baseboard,
        bios_version=str(sys_raw_init.get("bios_version") or "").strip(),
        gpu_name=str(sys_raw_init.get("gpu_name") or "").strip(),
        total_ram_bytes=int(ram_gb_val * (1024**3)) if ram_gb_val > 0 else 0,
        system_family=family,
    )
    if mfg or model or family or baseboard:
        device_class, friendly, advisories = classify_handheld_model(
            mfg,
            model,
            family,
            baseboard_product=baseboard,
            bios_version=str(sys_raw_init.get("bios_version") or "").strip(),
            gpu_name=str(sys_raw_init.get("gpu_name") or "").strip(),
            total_ram_bytes=int(ram_gb_val * (1024**3)) if ram_gb_val > 0 else 0,
        )
    else:
        device_class, friendly, advisories = "unknown", "Windows Handheld", []

    hw = HardwareProfile(
        manufacturer=mfg,
        model=model,
        system_family=family,
        device_class=device_class,
        friendly_name=friendly,
        total_ram_gb=ram_gb_val,
        os_caption=str(hw_raw.get("os_caption") or "").strip(),
        os_build=str(hw_raw.get("os_build") or "").strip(),
        advisories=advisories,
    )

    env_raw = raw.get("environment") if isinstance(raw.get("environment"), dict) else {}
    vols = env_raw.get("volumes") if isinstance(env_raw.get("volumes"), list) else []
    backup_root = choose_backup_root(
        vols,
        user_profile=str(env_raw.get("user_profile") or ""),
        preferred_data_root=eff_data_root,
        preferred_min_total_gib=preferred_min_total_gib,
        min_free_gib=min_free_gib,
    )
    env = DiscoveredEnvironment(
        username=str(env_raw.get("username") or ""),
        steam_path=str(env_raw.get("steam_path") or ""),
        steam_libraries=list(env_raw.get("steam_libraries") or []),
        xbox_roots=list(env_raw.get("xbox_roots") or []),
        emulation_roots=list(env_raw.get("emulation_roots") or []),
        volumes=vols,
        backup_root=backup_root,
        epic_roots=list(env_raw.get("epic_roots") or []),
        gog_roots=list(env_raw.get("gog_roots") or []),
        user_profile=str(env_raw.get("user_profile") or ""),
    )

    vol_map = {str(v.get("letter") or "").upper(): v for v in vols}
    raw_games = raw.get("games") if isinstance(raw.get("games"), list) else []
    enriched_games: list[dict[str, Any]] = []
    for g in raw_games:
        if not isinstance(g, dict):
            continue
        drive = str(g.get("drive") or "").upper()
        vol = vol_map.get(drive, {})
        item = dict(g)
        item["filesystem"] = vol.get("fs", item.get("filesystem", ""))
        item["can_move_to_sd"] = item.get("store") == "steam"
        enriched_games.append(item)

    mod_groups = classify_moddable_games(
        enriched_games,
        user_excluded=eff_excluded,
        custom_targets=custom_targets,
    )

    sys_info: dict[str, Any] = dict(raw.get("system")) if isinstance(raw.get("system"), dict) else {}
    if not res.ok or not raw:
        sys_info.setdefault("raw_error", (res.stderr or "Could not parse handheld snapshot.").strip())

    if effective_mode == "local_handheld":
        raw_sshd = str(sys_info.get("sshd_status") or "").strip()
        if not raw_sshd or raw_sshd.lower() in ("stopped", "not installed", "disabled"):
            sys_info["sshd_status"] = "Not needed in local mode"
        sys_info["sshd_note"] = "Running directly on this handheld; remote SSH can stay off."

    disk_entries = sys_info.get("disk_health") if isinstance(sys_info.get("disk_health"), list) else []
    unhealthy_disks = [
        d
        for d in disk_entries
        if isinstance(d, dict)
        and str(d.get("health_status") or "").strip().lower() not in ("", "healthy", "ok", "unknown", "0")
    ]
    if disk_entries:
        sys_info["disk_health_summary"] = "Attention" if unhealthy_disks else "Healthy"
    else:
        sys_info.setdefault("disk_health_summary", "Unknown")

    warnings = list(hw.advisories)
    warn_ratio = max(0.0, float(low_space_warn_fraction))
    pct_label = f"{warn_ratio * 100:.0f}%"
    for v in env.volumes:
        total = int(v.get("total_bytes") or 0)
        free = int(v.get("free_bytes") or 0)
        # A tenth of a large drive is still plenty of room.
        if total > 0 and (free / total) < warn_ratio and free < LOW_SPACE_CEILING_BYTES:
            free_gib = free / (1024**3)
            letter = v.get("letter", "?")
            warnings.append(
                f"Drive {letter}: is below {pct_label} free space ({free_gib:.1f} GiB left). "
                f"Keeping at least {pct_label} free helps Windows updates and game patches run smoothly."
            )

    if sys_info.get("defender_enabled") is False or sys_info.get("realtime_protection") is False:
        warnings.append("Windows Security real-time protection appears turned off.")

    gpu_provider = str(sys_info.get("gpu_driver_provider") or "")
    gpu_name = str(sys_info.get("gpu_name") or "")
    if _is_generic_microsoft_display_driver(gpu_provider, gpu_name):
        gpu_tip = (
            "Windows is currently using the generic Microsoft Basic Display driver. "
            "Check MyASUS, Armoury Crate SE, Legion Space, or Windows Update for official graphics driver updates."
        )
        sys_info["gpu_advisory"] = gpu_tip
        warnings.append(gpu_tip)

    for bad_disk in unhealthy_disks:
        d_name = str(bad_disk.get("name") or "Storage drive")
        d_state = str(bad_disk.get("health_status") or "Warning")
        warnings.append(
            f"{d_name} reported health status '{d_state}'. "
            "Back up important saves and check official diagnostics in MyASUS or Windows Storage settings."
        )

    presets_current = (
        dict(raw.get("presets_current"))
        if isinstance(raw.get("presets_current"), dict)
        else {
            "is_admin": bool(sys_info.get("is_admin", False)),
            "fast_startup_enabled": bool(sys_info.get("fast_startup_enabled", False)),
            "all_schemes_hibernate": False,
            "bag_safe_wake_guard_enabled": False,
            "has_backup": False,
        }
    )
    presets_current.setdefault("bag_safe_wake_guard_enabled", False)
    sys_info.setdefault(
        "all_schemes_hibernate",
        bool(presets_current.get("all_schemes_hibernate", False)),
    )
    streaming_detected = (
        dict(raw.get("streaming_detected"))
        if isinstance(raw.get("streaming_detected"), dict)
        else {}
    )

    streaming_block = {
        "options": STREAMING_OPTIONS,
        "detected": streaming_detected,
        "emulation_roots": env.emulation_roots,
    }
    cap_probe_raw = raw.get("capabilities_probe") if isinstance(raw.get("capabilities_probe"), dict) else {}
    caps_snapshot_input = {
        "environment": env.to_dict(),
        "games": enriched_games,
        "streaming": streaming_block,
        "capabilities_probe": cap_probe_raw,
    }
    capabilities_payload = inspect_capabilities(None, config, snapshot=caps_snapshot_input)

    return {
        "mode": effective_mode,
        "hardware": hw.to_dict(),
        "handheld_profile": handheld_prof.to_dict(),
        "environment": env.to_dict(),
        "system": sys_info,
        "warnings": warnings,
        "games": mod_groups["active"],
        "excluded": mod_groups["excluded"],
        "presets": PRESET_DEFINITIONS,
        "presets_current": presets_current,
        "streaming": streaming_block,
        "capabilities_probe": cap_probe_raw,
        "capabilities": capabilities_payload,
    }
