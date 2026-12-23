"""Single-call pre-trip battery, sleep-guard, storage, Steam offline, and save-freshness check."""

from __future__ import annotations

import json
import re
import time
from typing import Any

from ally_companion.discovery.paths import DISCOVER_ENVIRONMENT_REMOTE_SNIPPET
from ally_companion.discovery.services import SERVICE_STATE_REMOTE_SNIPPET
from ally_companion.features.battery import (
    HIBERNATE_PROBE_REMOTE_PY,
    HIBERNATE_UNAVAILABLE_MESSAGE,
    HIBERNATE_UNKNOWN_MESSAGE,
    WINDOWS_UPDATE_WAKE_MARKERS,
)
from ally_companion.safety import (
    SafetyViolationError,
    epoch_to_local_iso,
)
from ally_companion.safety import (
    local_iso_now as _now_local_iso,
)
from ally_companion.transport.base import HandheldTransport


def _sanitize_wake_timer_label(raw_line: str) -> str:
    """Redact user profile directory segments from Windows wake timer descriptions."""
    cleaned = re.sub(r"(?i)[A-Za-z]:\\Users\\[^\\/\r\n\"']+", r"C:\\Users\\<user>", (raw_line or "").strip())
    cleaned = re.sub(r"/Users/[^/\r\n\"']+", "/Users/<user>", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:160]


_TRAVEL_PROBE_REMOTE_SNIPPET = (
    DISCOVER_ENVIRONMENT_REMOTE_SNIPPET
    + HIBERNATE_PROBE_REMOTE_PY
    + SERVICE_STATE_REMOTE_SNIPPET
    + r"""
import time as _tr_time

def _redact_user_segments(raw_s):
    s = re.sub(r"(?i)[A-Za-z]:\\Users\\[^\\/\r\n\"']+", r"C:\\Users\\<user>", str(raw_s or "").strip())
    s = re.sub(r"/Users/[^/\r\n\"']+", "/Users/<user>", s)
    return re.sub(r"\s+", " ", s).strip()[:160]

def _parse_loginusers_redacted_remote(vdf_path):
    if not _safe_isfile(vdf_path):
        return {"vdf_found": False, "user_count": 0}
    try:
        with open(vdf_path, "r", encoding="utf-8", errors="replace") as fh:
            src = fh.read().lstrip("\ufeff")
    except OSError:
        return {"vdf_found": False, "user_count": 0}

    allowed = {
        "rememberpassword",
        "allowautologin",
        "mostrecent",
        "wantsofflinemode",
        "skipofflinemodewarning",
    }
    tokens = []
    i = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c in (" ", "\t", "\r", "\n"):
            i += 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            i += 2
            while i < n and src[i] not in ("\r", "\n"):
                i += 1
            continue
        if c in ("{", "}"):
            tokens.append(("b", c))
            i += 1
            continue
        if c == '"':
            i += 1
            buf = []
            while i < n:
                ch = src[i]
                if ch == "\\" and i + 1 < n:
                    buf.append(src[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    i += 1
                    break
                buf.append(ch)
                i += 1
            tokens.append(("s", "".join(buf)))
            continue
        st_i = i
        while i < n and src[i] not in (" ", "\t", "\r", "\n", "{", "}", '"'):
            i += 1
        tokens.append(("s", src[st_i:i]))

    depth = 0
    in_users = False
    pkey = None
    cflags = None
    records = []
    for kind, val in tokens:
        if kind == "s":
            if depth == 0:
                pkey = val.strip().lower()
            elif depth == 1 and in_users:
                pkey = "_u"
            elif depth == 2 and in_users and cflags is not None:
                if pkey is None:
                    lk = val.strip().lower()
                    pkey = lk if lk in allowed else "_skip"
                else:
                    if pkey in allowed:
                        cflags[pkey] = val.strip()
                    pkey = None
            else:
                pkey = None
        else:
            if val == "{":
                if depth == 0 and pkey == "users":
                    in_users = True
                elif depth == 1 and in_users and pkey == "_u":
                    cflags = {}
                pkey = None
                depth += 1
            elif val == "}":
                if depth == 2 and in_users and cflags is not None:
                    rpw = cflags.get("rememberpassword") == "1" or cflags.get("allowautologin") == "1"
                    if "rememberpassword" in cflags:
                        rpw = cflags["rememberpassword"] == "1"
                    records.append({
                        "most_recent": cflags.get("mostrecent") == "1",
                        "remember_password": bool(rpw),
                        "wants_offline": cflags.get("wantsofflinemode") == "1",
                        "skip_offline_warning": cflags.get("skipofflinemodewarning") == "1",
                    })
                    cflags = None
                elif depth == 1 and in_users:
                    in_users = False
                pkey = None
                depth = max(0, depth - 1)

    mr = next((r for r in records if r["most_recent"]), None)
    if mr is None and len(records) == 1:
        mr = records[0]
    return {
        "vdf_found": True,
        "user_count": len(records),
        "most_recent_found": mr is not None,
        "most_recent_remember_password": bool(mr["remember_password"]) if mr else False,
        "most_recent_wants_offline": bool(mr["wants_offline"]) if mr else False,
        "most_recent_skip_offline_warning": bool(mr["skip_offline_warning"]) if mr else False,
        "any_remember_password": any(r["remember_password"] for r in records),
        "any_wants_offline": any(r["wants_offline"] for r in records),
    }

def _latest_backup_mtime_in_roots(candidate_dirs):
    latest_ts = 0.0
    other = {"epoch": 0.0, "path": ""}

    def _note_zip(path, folder):
        # Only backups made by this app count: a zip someone made by hand may cover a single game.
        nonlocal latest_ts
        when = float(os.path.getmtime(path))
        in_saves = os.path.basename(os.path.normpath(folder)).lower() == "saves"
        if in_saves or os.path.basename(path).lower().startswith("emudecksaves"):
            latest_ts = max(latest_ts, when)
        elif when > other["epoch"]:
            other.update(epoch=when, path=_redact_user_segments(os.path.dirname(path)))

    checked_dirs = []
    seen_real = set()
    for d in candidate_dirs:
        if not d or _safe_islink(d) or not _safe_isdir(d):
            continue
        try:
            rk = os.path.normcase(os.path.realpath(d))
        except OSError:
            continue
        if rk in seen_real:
            continue
        seen_real.add(rk)
        checked_dirs.append(d)
        for entry in _safe_listdir(d):
            full = os.path.join(d, entry)
            if _safe_islink(full):
                continue
            try:
                if _safe_isfile(full) and entry.lower().endswith(".zip"):
                    _note_zip(full, d)
                elif _safe_isdir(full):
                    for marker in ("snapshot_manifest.json", "mapping.yaml"):
                        mp = os.path.join(full, marker)
                        if _safe_isfile(mp) and not _safe_islink(mp):
                            latest_ts = max(latest_ts, float(os.path.getmtime(mp)))
                    for sub_fn in _safe_listdir(full):
                        sub_p = os.path.join(full, sub_fn)
                        if not _safe_islink(sub_p) and _safe_isfile(sub_p) and sub_fn.lower().endswith(".zip"):
                            _note_zip(sub_p, d)
            except OSError:
                continue
    return latest_ts, checked_dirs, other

def probe_travel_readiness(preferred_data_root=""):
    sim = {}
    sim_env = os.environ.get("ALLY_TRAVEL_SIM_JSON", "").strip()
    if sim_env:
        try:
            parsed_sim = json.loads(sim_env)
            if isinstance(parsed_sim, dict):
                sim = parsed_sim
        except ValueError:
            sim = {}

    steam_override = os.environ.get("ALLY_STEAM_PATH", "").strip()
    eff_steam = steam_override or steam_path
    if steam_override:
        eff_libs = [eff_steam] if _safe_isdir(eff_steam) else []
    else:
        eff_libs = list(libs)
        if eff_steam and _safe_isdir(eff_steam) and eff_steam not in eff_libs:
            eff_libs.insert(0, eff_steam)

    # 1. Battery & AC state
    battery_pct = sim.get("battery_percent")
    on_ac = sim.get("on_ac")
    if battery_pct is None and os.name == "nt" and hasattr(ctypes, "windll"):
        try:
            class _TR_POWER_STATUS(ctypes.Structure):
                _fields_ = [
                    ("ACLineStatus", ctypes.c_ubyte),
                    ("BatteryFlag", ctypes.c_ubyte),
                    ("BatteryLifePercent", ctypes.c_ubyte),
                    ("SystemStatusFlag", ctypes.c_ubyte),
                    ("BatteryLifeTime", wintypes.DWORD),
                    ("BatteryFullLifeTime", wintypes.DWORD),
                ]
            pwr = _TR_POWER_STATUS()
            if ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(pwr)):
                if pwr.BatteryFlag != 128 and pwr.BatteryLifePercent <= 100:
                    battery_pct = int(pwr.BatteryLifePercent)
                if pwr.ACLineStatus in (0, 1):
                    on_ac = bool(pwr.ACLineStatus == 1)
        except Exception:
            pass

    # 2. Power button Hibernate & battery wake timers
    pbutton_hibernate = sim.get("pbutton_all_hibernate")
    rtcwake_dc = sim.get("rtcwake_dc")
    wake_timers = sim.get("active_wake_timers")
    if isinstance(wake_timers, list):
        wake_timers = [_redact_user_segments(x) for x in wake_timers if str(x).strip()]
    else:
        wake_timers = None
    hibernate_available = sim.get("hibernate_available")
    if "hibernate_available" not in sim:
        hibernate_available = _probe_hibernate_available()

    if os.name == "nt" and (pbutton_hibernate is None or rtcwake_dc is None):
        try:
            lraw = subprocess.check_output(
                ["powercfg", "/list"],
                text=True,
                errors="replace",
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            schemes = []
            for m in re.finditer(r"([0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})", lraw):
                g = m.group(1).lower()
                if g not in schemes:
                    schemes.append(g)
            # A plan that cannot be read leaves both answers unknown (None) rather than safe.
            if rtcwake_dc is None and schemes:
                rtc_vals = []
                for g in schemes:
                    rraw = subprocess.check_output(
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
                    rvals = re.findall(r"0x([0-9a-fA-F]{8})", rraw)
                    rtc_vals.append(int(rvals[-1], 16) if len(rvals) >= 2 else None)
                if None not in rtc_vals:
                    rtcwake_dc = max(rtc_vals)
            if pbutton_hibernate is None and schemes:
                all_hib = True
                for g in schemes:
                    qraw = subprocess.check_output(
                        ["powercfg", "/qh", g, "SUB_BUTTONS", "PBUTTONACTION"],
                        text=True,
                        errors="replace",
                        timeout=5,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    hvals = re.findall(r"0x([0-9a-fA-F]{8})", qraw)
                    if len(hvals) >= 2:
                        if int(hvals[-2], 16) != 2 or int(hvals[-1], 16) != 2:
                            all_hib = False
                    elif all_hib:
                        all_hib = None
                pbutton_hibernate = all_hib
        except Exception:
            pass

        if "active_wake_timers" not in sim:
            try:
                wraw = subprocess.check_output(
                    ["powercfg", "/waketimers"],
                    text=True,
                    errors="replace",
                    timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                # powercfg localizes its sentences, so look for the untranslated owner tag as well.
                found_timers = []
                for ln in (wraw or "").splitlines():
                    s = ln.strip()
                    low = s.lower()
                    if "timer set by" in low or "updateorchestrator" in low or re.search(r"\[[A-Z][A-Z ]*\]", s):
                        found_timers.append(_redact_user_segments(s))
                wake_timers = found_timers
            except Exception:
                wake_timers = None

    # 3. Volumes (C: and D:)
    eff_vols = sim.get("volumes") if isinstance(sim.get("volumes"), list) else vols

    # 4. Steam loginusers.vdf (redacted inside remote process before serialization)
    steam_info = {"steam_installed": bool(eff_steam), "vdf_found": False, "user_count": 0}
    if eff_steam:
        vdf_file = os.path.join(eff_steam, "config", "loginusers.vdf")
        parsed_vdf = _parse_loginusers_redacted_remote(vdf_file)
        steam_info = {"steam_installed": True, **parsed_vdf}

    # 5. Save backup freshness
    sec_drive = os.environ.get("ALLY_SECONDARY_DRIVE", "").strip()
    backup_candidates = []
    if preferred_data_root:
        backup_candidates.append(preferred_data_root)
        backup_candidates.append(os.path.join(preferred_data_root, "Saves"))
        backup_candidates.append(os.path.join(preferred_data_root, "SaveBackups"))
    if any(str(v.get("letter") or "").strip().upper() == "D" for v in eff_vols if isinstance(v, dict)):
        backup_candidates.append(r"D:\SaveBackups")
        backup_candidates.append(r"D:\AllyCompanion\Saves")
    if sec_drive:
        backup_candidates.append(os.path.join(sec_drive, "SaveBackups"))
        backup_candidates.append(os.path.join(sec_drive, "AllyCompanion", "Saves"))
    if user_profile:
        backup_candidates.append(os.path.join(user_profile, "AllyCompanion", "SaveBackups"))
        backup_candidates.append(os.path.join(user_profile, "AllyCompanion", "Saves"))

    latest_bak_ts, checked_bak_dirs, other_bak = _latest_backup_mtime_in_roots(backup_candidates)

    # 6. Ephemeral remote desktop & active game downloads
    rustdesk_running = bool(sim.get("rustdesk_running", False))
    if "rustdesk_running" not in sim and os.name == "nt":
        rustdesk_running = ally_service_state("RustDesk") == "Running"
        if not rustdesk_running:
            try:
                traw = subprocess.check_output(
                    ["tasklist", "/FI", "IMAGENAME eq rustdesk.exe", "/NH"],
                    text=True,
                    errors="replace",
                    timeout=5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if "rustdesk.exe" in (traw or "").lower():
                    rustdesk_running = True
            except Exception:
                pass

    active_downloads = []
    if isinstance(sim.get("active_downloads"), list):
        active_downloads = [str(x) for x in sim["active_downloads"] if str(x).strip()]
    for lib in eff_libs:
        dl_dir = os.path.join(lib, "steamapps", "downloading")
        if not _safe_isdir(dl_dir):
            continue
        for ent in _safe_listdir(dl_dir):
            full_dl = os.path.join(dl_dir, ent)
            if _safe_isdir(full_dl) and _safe_listdir(full_dl):
                label = "Steam Update"
                if ent.isdigit():
                    try:
                        with open(os.path.join(lib, "steamapps", f"appmanifest_{ent}.acf"), encoding="utf-8", errors="replace") as mf:
                            named = re.search(r'"name"\s+"([^"]+)"', mf.read(65536))
                        label = named.group(1).strip() if named else label
                    except OSError:
                        pass
                if label not in active_downloads:
                    active_downloads.append(label)

    return {
        "now_epoch": float(sim.get("now_epoch") or _tr_time.time()),
        "battery_percent": battery_pct,
        "on_ac": on_ac,
        "pbutton_all_hibernate": pbutton_hibernate,
        "rtcwake_dc": rtcwake_dc,
        "hibernate_available": hibernate_available,
        "active_wake_timers": wake_timers,
        "volumes": eff_vols,
        "steam": steam_info,
        "latest_backup_epoch": latest_bak_ts,
        "checked_backup_dirs": checked_bak_dirs,
        "other_backup": other_bak,
        "rustdesk_running": rustdesk_running,
        "active_downloads": active_downloads,
    }
"""
)


def _days_ago(days: float) -> str:
    whole = int(days)
    return "less than a day ago" if whole < 1 else "1 day ago" if whole == 1 else f"{whole} days ago"


def evaluate_travel_readiness(
    probe: dict[str, Any],
    *,
    battery_ready_pct: int = 75,
    battery_advisory_pct: int = 40,
    asus_battery_care_floor_pct: int = 78,
    asus_battery_care_ceiling_pct: int = 82,
    min_c_free_gib: float = 20.0,
    min_sd_free_gib: float = 2.0,
    backup_stale_days: int = 7,
) -> dict[str, Any]:
    """Evaluate raw travel readiness probe metrics into 6 structured pre-trip checks."""
    checks: list[dict[str, Any]] = []
    now_epoch = float(probe.get("now_epoch") or time.time())

    # 1. Battery Charge
    raw_bat = probe.get("battery_percent")
    on_ac = probe.get("on_ac")
    ac_label = " and plugged in" if on_ac is True else ""

    if raw_bat is None:
        bat_status = "advisory"
        bat_detail = "Could not read the battery. Check it on the handheld before you leave."
        bat_fix: str | None = "check_battery_level"
        bat_metrics: dict[str, Any] = {"battery_percent": None, "on_ac": on_ac, "battery_care_detected": False}
    else:
        bat_pct = max(0, min(100, int(raw_bat)))
        battery_care = bool(
            on_ac is True
            and int(asus_battery_care_floor_pct) <= bat_pct <= int(asus_battery_care_ceiling_pct)
        )
        bat_metrics = {
            "battery_percent": bat_pct,
            "on_ac": on_ac,
            "battery_care_detected": battery_care,
        }
        if bat_pct >= int(battery_ready_pct):
            bat_status = "ready"
            bat_fix = None
            if battery_care:
                bat_detail = (
                    f"The battery is at {bat_pct}%{ac_label}. It seems to stop at 80%, which is the 80% Battery Care "
                    "setting. For a long trip, you can turn on a full charge in MyASUS or Armoury Crate."
                )
            else:
                bat_detail = f"The battery is at {bat_pct}%{ac_label}."
        elif bat_pct >= int(battery_advisory_pct):
            bat_status = "advisory"
            bat_fix = "plug_in_charger"
            bat_detail = (
                f"The battery is at {bat_pct}%{ac_label}. Charge it above {int(battery_ready_pct)}% before you go."
            )
        else:
            bat_status = "action_needed"
            bat_fix = "plug_in_charger"
            bat_detail = (
                f"The battery is low, at {bat_pct}%{ac_label}. Charge it before you leave."
            )

    checks.append({
        "id": "battery_charge",
        "title": "Battery",
        "status": bat_status,
        "detail": bat_detail,
        "quick_fix_action": bat_fix,
        "metrics": bat_metrics,
    })

    # 2. Bag-Safe Sleep & Wake Guard
    pbutton_hib = probe.get("pbutton_all_hibernate")
    rtcwake_dc = probe.get("rtcwake_dc")
    raw_timers = probe.get("active_wake_timers")
    wake_timers = (
        [_sanitize_wake_timer_label(str(t)) for t in raw_timers if str(t).strip()]
        if isinstance(raw_timers, list)
        else []
    )
    timers_known = isinstance(raw_timers, list)
    for_update = any(mark in " ".join(wake_timers).lower() for mark in WINDOWS_UPDATE_WAKE_MARKERS)
    planned_wake = "Windows Update is set to wake it" if for_update else "something is set to wake it"
    rtcwake_enabled = rtcwake_dc is not None and int(rtcwake_dc) != 0
    raw_hibernate = probe.get("hibernate_available")
    hibernate_available = raw_hibernate if isinstance(raw_hibernate, bool) else None

    if hibernate_available is False:
        sleep_status = "action_needed"
        sleep_fix: str | None = None
        sleep_detail = HIBERNATE_UNAVAILABLE_MESSAGE
    elif pbutton_hib is False:
        sleep_status = "action_needed"
        sleep_fix = "apply_preset:hibernate_on_power_button"
        extra_wake = f" {planned_wake[0].upper()}{planned_wake[1:]}." if wake_timers else ""
        sleep_detail = (
            "The power button only puts it to sleep, so it can wake up and get hot inside a bag."
            f"{extra_wake}"
        )
    elif rtcwake_enabled or (wake_timers and rtcwake_dc is None):
        sleep_status = "advisory"
        sleep_fix = "disable_battery_wake_timers"
        reasons: list[str] = []
        if rtcwake_enabled and not for_update:
            reasons.append("Windows may wake it for updates")
        if wake_timers:
            reasons.append(planned_wake)
        sleep_detail = (
            "The power button turns it fully off, but " + " and ".join(reasons) + ". "
            "Choose Stop It Waking in a Bag, or shut it down before you pack it."
        )
    elif pbutton_hib is not True:
        sleep_status = "advisory"
        sleep_fix = "apply_preset:hibernate_on_power_button"
        sleep_detail = "Could not check what the power button does. Shut the handheld down before you pack it."
    elif hibernate_available is None:
        sleep_status = "advisory"
        sleep_fix = None
        sleep_detail = HIBERNATE_UNKNOWN_MESSAGE
    elif rtcwake_dc is None:
        sleep_status = "advisory"
        sleep_fix = "disable_battery_wake_timers"
        sleep_detail = (
            "Could not check whether Windows may wake it. Shut it down before you pack it."
        )
    elif not timers_known:
        sleep_status = "advisory"
        sleep_fix = None
        sleep_detail = (
            "Your settings keep it asleep in a bag, but Windows did not say whether anything else plans to wake it. "
            "That usually needs administrator permission."
        )
    else:
        sleep_status = "ready"
        sleep_fix = None
        sleep_detail = "The power button turns it fully off, and nothing can wake it on battery."
        if wake_timers:
            sleep_detail += " Windows has a wake-up planned, but it can only happen while plugged in."

    checks.append({
        "id": "bag_safe_sleep_guard",
        "title": "Staying Asleep in a Bag",
        "status": sleep_status,
        "detail": sleep_detail,
        "quick_fix_action": sleep_fix,
        "metrics": {
            "pbutton_all_hibernate": pbutton_hib,
            "rtcwake_dc": rtcwake_dc,
            "hibernate_available": hibernate_available,
            "wake_timers_readable": timers_known,
            "active_wake_timers": wake_timers,
        },
    })

    # 3. SSD & microSD Storage Headroom
    vols = [v for v in (probe.get("volumes") or []) if isinstance(v, dict)]
    c_vol = next((v for v in vols if str(v.get("letter") or "").strip().upper() == "C"), None)
    d_vol = next((v for v in vols if str(v.get("letter") or "").strip().upper() == "D"), None)

    min_c_gib = max(1.0, float(min_c_free_gib))
    min_d_gib = max(0.5, float(min_sd_free_gib))

    d_note = ""
    d_low = False
    d_free_gib: float | None = None
    d_fs = ""
    if d_vol is not None:
        d_free_gib = round(max(0, int(d_vol.get("free_bytes") or 0)) / (1024.0**3), 1)
        d_fs = str(d_vol.get("fs") or "Unknown").strip() or "Unknown"
        d_note = f" D: has {d_free_gib:.0f} GiB free."
        if d_free_gib < min_d_gib:
            d_low = True

    if c_vol is None:
        stor_status = "advisory"
        stor_fix: str | None = "open_storage_manager"
        stor_detail = "Could not check the free space on C:." + d_note
        c_free_gib: float | None = None
    else:
        c_free_gib = round(max(0, int(c_vol.get("free_bytes") or 0)) / (1024.0**3), 1)
        if c_free_gib < min_c_gib:
            stor_status = "action_needed"
            stor_fix = "open_storage_manager"
            stor_detail = (
                f"C: has only {c_free_gib:.1f} GiB free. Windows and games need at least {min_c_gib:.0f} GiB "
                f"to run well.{d_note}"
            )
        elif d_low:
            stor_status = "advisory"
            stor_fix = "open_storage_manager"
            stor_detail = (
                f"C: has {c_free_gib:.0f} GiB free, but D: has only {d_free_gib:.1f} GiB."
            )
        else:
            stor_status = "ready"
            stor_fix = None
            stor_detail = f"C: has {c_free_gib:.0f} GiB free." + d_note

    checks.append({
        "id": "storage_headroom",
        "title": "Free Space",
        "status": stor_status,
        "detail": stor_detail,
        "quick_fix_action": stor_fix,
        "metrics": {
            "c_free_gib": c_free_gib,
            "d_present": d_vol is not None,
            "d_free_gib": d_free_gib,
            "d_filesystem": d_fs,
        },
    })

    # 4. Steam Offline Login Token (strictly redacted)
    steam_raw = probe.get("steam") if isinstance(probe.get("steam"), dict) else {}
    steam_installed = bool(steam_raw.get("steam_installed", False))
    vdf_found = bool(steam_raw.get("vdf_found", False))
    user_count = max(0, int(steam_raw.get("user_count") or 0))
    mr_rem = bool(steam_raw.get("most_recent_remember_password", False))
    any_rem = bool(steam_raw.get("any_remember_password", False))
    wants_offline = bool(steam_raw.get("most_recent_wants_offline", False))

    if not steam_installed:
        st_status = "advisory"
        st_fix: str | None = None
        st_detail = "Steam was not found on this handheld."
    elif not vdf_found or user_count == 0:
        st_status = "action_needed"
        st_fix = "launch_steam_sign_in"
        st_detail = (
            "Nobody is signed in to Steam. While you have Wi-Fi, open Steam and sign in with Remember me ticked."
        )
    elif mr_rem:
        st_status = "ready"
        st_fix = None
        mode_str = (
            "Steam is in Offline Mode."
            if wants_offline
            else "Start any new game once while you still have Wi-Fi, so it also works offline."
        )
        st_detail = f"Steam remembers your sign-in. {mode_str}"
    elif any_rem:
        st_status = "advisory"
        st_fix = "verify_steam_offline_login"
        st_detail = (
            "Steam does not remember the last account that signed in. While you have Wi-Fi, open Steam and check "
            "that it signs in by itself."
        )
    else:
        st_status = "action_needed"
        st_fix = "launch_steam_sign_in"
        st_detail = (
            "Steam will ask for your password, which it can't check without internet. While you have Wi-Fi, sign in "
            "with Remember me ticked."
        )

    checks.append({
        "id": "steam_offline_token",
        "title": "Steam Without Internet",
        "status": st_status,
        "detail": st_detail,
        "quick_fix_action": st_fix,
        "metrics": {
            "steam_installed": steam_installed,
            "vdf_found": vdf_found,
            "cached_profile_count": user_count,
            "most_recent_remember_password": mr_rem,
            "any_remember_password": any_rem,
            "wants_offline_mode": wants_offline,
        },
    })

    # 5. Save Backup Freshness
    latest_bak_ts = float(probe.get("latest_backup_epoch") or 0.0)
    stale_limit = max(1, int(backup_stale_days))
    if latest_bak_ts <= 0:
        bak_status = "advisory"
        bak_fix: str | None = "run_save_backup"
        bak_iso = ""
        age_days: float | None = None
        bak_detail = "Your saves have not been backed up here yet. Back them up before you go."
        other_bak = probe.get("other_backup")
        if isinstance(other_bak, dict) and float(other_bak.get("epoch") or 0.0) > 0:
            bak_detail += (
                f" A backup made some other way on {epoch_to_local_iso(float(other_bak['epoch']))[:10]} is in "
                f"{other_bak.get('path') or 'another folder'}, but it may not cover every game."
            )
    else:
        bak_iso = epoch_to_local_iso(latest_bak_ts)
        age_days = round(max(0.0, (now_epoch - latest_bak_ts) / 86400.0), 1)
        if age_days <= float(stale_limit):
            bak_status = "ready"
            bak_fix = None
            bak_detail = f"Your last backup was {_days_ago(age_days)}."
        else:
            bak_status = "advisory"
            bak_fix = "run_save_backup"
            bak_detail = (
                f"Your last backup was {_days_ago(age_days)}. Make a new one before you go."
            )

    checks.append({
        "id": "save_backup_freshness",
        "title": "Save Backup",
        "status": bak_status,
        "detail": bak_detail,
        "quick_fix_action": bak_fix,
        "metrics": {
            "latest_backup_at": bak_iso,
            "age_days": age_days,
            "stale_threshold_days": stale_limit,
        },
    })

    # 6. Zero Battery-Draining Background Remotes / Downloads
    rustdesk_on = bool(probe.get("rustdesk_running", False))
    raw_dls = probe.get("active_downloads")
    active_dls = [str(x) for x in raw_dls if str(x).strip()] if isinstance(raw_dls, list) else []

    if rustdesk_on:
        bg_status = "action_needed"
        bg_fix: str | None = "stop_remote_desktop"
        dl_suffix = f" A game is also downloading ({', '.join(active_dls)})." if active_dls else ""
        bg_detail = (
            "The remote desktop app (RustDesk) is still running and uses battery. Close it on the handheld." + dl_suffix
        )
    elif active_dls:
        bg_status = "advisory"
        bg_fix = "pause_game_downloads"
        bg_detail = (
            f"A game is still downloading ({', '.join(active_dls)}). Let it finish or pause it before you leave Wi-Fi."
        )
    else:
        bg_status = "ready"
        bg_fix = None
        bg_detail = "No downloads or remote desktop are running."

    checks.append({
        "id": "background_drain_guard",
        "title": "Running in the Background",
        "status": bg_status,
        "detail": bg_detail,
        "quick_fix_action": bg_fix,
        "metrics": {
            "rustdesk_running": rustdesk_on,
            "active_downloads": active_dls,
        },
    })

    score_passed = sum(1 for c in checks if c["status"] == "ready")
    score_total = len(checks)
    if any(c["status"] == "action_needed" for c in checks):
        overall_status = "action_needed"
    elif any(c["status"] == "advisory" for c in checks):
        overall_status = "advisory"
    else:
        overall_status = "ready"

    return {
        "ok": True,
        "overall_status": overall_status,
        "score_passed": score_passed,
        "score_total": score_total,
        "checks": checks,
        "checked_at": _now_local_iso(),
    }


def run_travel_readiness_check(
    transport: HandheldTransport,
    config: Any = None,
    *,
    timeout: int = 30,
    battery_ready_pct: int = 75,
    battery_advisory_pct: int = 40,
    asus_battery_care_floor_pct: int = 78,
    asus_battery_care_ceiling_pct: int = 82,
    min_c_free_gib: float = 20.0,
    min_sd_free_gib: float = 2.0,
    backup_stale_days: int = 7,
) -> dict[str, Any]:
    """Run a single batched read-only inspection of 6 travel and flight readiness items.

    Args:
        transport: Active handheld transport.
        config: Optional ``CompanionConfig`` or configuration dictionary for custom data roots.
        timeout: Remote Python inspection timeout in seconds.
        battery_ready_pct: Minimum battery percentage marked ``"ready"``.
        battery_advisory_pct: Minimum battery percentage marked ``"advisory"`` before ``"action_needed"``.
        asus_battery_care_floor_pct: Lower percentage bound for noting ASUS 80% Battery Care on AC.
        asus_battery_care_ceiling_pct: Upper percentage bound for noting ASUS 80% Battery Care on AC.
        min_c_free_gib: Minimum free internal ``C:`` capacity in GiB for Hibernate image and shader caches.
        min_sd_free_gib: Minimum free ``D:`` microSD capacity in GiB before raising an advisory.
        backup_stale_days: Maximum save backup age in days still considered fresh before travel.
    """
    preferred_root = ""
    if isinstance(config, dict):
        preferred_root = str(config.get("data_root") or "").strip()
    elif config is not None:
        preferred_root = str(getattr(config, "data_root", "") or "").strip()

    py = (
        _TRAVEL_PROBE_REMOTE_SNIPPET
        + f"\nprint(json.dumps(probe_travel_readiness({json.dumps(preferred_root)})))\n"
    )
    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        raise SafetyViolationError(
            (res.stderr or "Could not complete travel readiness check on handheld.").strip()
        )
    try:
        probe_data = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise SafetyViolationError("Handheld travel readiness check returned malformed JSON.") from exc
    if not isinstance(probe_data, dict):
        raise SafetyViolationError("Unexpected travel readiness payload from handheld.")

    return evaluate_travel_readiness(
        probe_data,
        battery_ready_pct=battery_ready_pct,
        battery_advisory_pct=battery_advisory_pct,
        asus_battery_care_floor_pct=asus_battery_care_floor_pct,
        asus_battery_care_ceiling_pct=asus_battery_care_ceiling_pct,
        min_c_free_gib=min_c_free_gib,
        min_sd_free_gib=min_sd_free_gib,
        backup_stale_days=backup_stale_days,
    )
