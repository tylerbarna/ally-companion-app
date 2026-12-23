"""Read-only battery health report, wake-timer diagnostics, and bag-safe sleep guidance."""

from __future__ import annotations

import json
import re
import subprocess
import tempfile  # noqa: F401 - bundled for embedded run_python payloads in frozen builds
import xml.etree.ElementTree as ET
from typing import Any

from ally_companion.safety import local_iso_now
from ally_companion.transport.base import HandheldTransport

SUB_SLEEP_GUID = "238c9fa8-0aad-41ed-83f4-97be242c8f20"
RTCWAKE_GUID = "bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d"

# Microsoft powercfg RTCWAKE setting indices:
# 0 = Disable, 1 = Enable, 2 = Important Wake Timers Only (Windows 11 default).
RTCWAKE_INDEX_LABELS: dict[int, str] = {
    0: "disabled",
    1: "enabled",
    2: "important_only",
}

# Microsoft Win32_Battery BatteryStatus CIM/WMI codes.
_AC_BATTERY_STATUS_CODES = frozenset({2, 3, 6, 7, 8, 9, 11})
_DC_BATTERY_STATUS_CODES = frozenset({1, 4, 5})
_BATTERY_STATUS_LABELS: dict[int, str] = {
    1: "On battery",
    2: "Plugged in",
    3: "Fully charged",
    4: "Low battery",
    5: "Critical battery",
    6: "Charging",
    7: "Charging",
    8: "Charging",
    9: "Charging, almost empty",
    10: "Unknown",
    11: "Partially charged",
}

_TIMER_HEADER_RE = re.compile(
    r"^Timer set by\s+(?:\[(?P<owner_type>[^\]]+)\]\s+)?(?P<owner>.+?)\s+expires at\s+(?P<expires>.+?)\.?\s*$",
    re.IGNORECASE,
)
# powercfg localizes its sentences, but not the bracketed owner tag (such as "[SERVICE]").
_LOCALIZED_TIMER_HEADER_RE = re.compile(r"\[(?P<owner_type>[A-Z][A-Z ]*)\]\s+(?P<owner>.+)$")
WINDOWS_UPDATE_WAKE_MARKERS = (
    "updateorchestrator",
    "windowsupdate",
    "schedule wake to work",
    "universal orchestrator",
    "musnotification",
    "maintenance activator",
    "reboot",
)
_REQUEST_SECTIONS = (
    "DISPLAY",
    "SYSTEM",
    "AWAYMODE",
    "EXECUTION",
    "PERFBOOST",
    "ACTIVELOCKSCREEN",
)

# Shared by the battery and travel remote payloads. ``GetPwrCapabilities`` is locale-independent and
# needs no elevation. SYSTEM_POWER_CAPABILITIES byte offsets (winnt.h): 6 = SystemS4,
# 8 = HiberFilePresent, 22 = HiberFileType (1 = reduced: Fast Startup only, cannot hibernate).
HIBERNATE_PROBE_REMOTE_PY = r"""
def _probe_hibernate_available():
    import ctypes as _hc
    import os as _ho
    if _ho.name != "nt":
        return None
    try:
        _hw = __import__("winreg")
        with _hw.OpenKey(_hw.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Power") as _hk:
            if int(_hw.QueryValueEx(_hk, "HibernateEnabled")[0]) == 0:
                return False
    except Exception:
        pass
    try:
        caps = (_hc.c_ubyte * 256)()
        fn = _hc.WinDLL("powrprof.dll").GetPwrCapabilities
        fn.restype = _hc.c_ubyte
        if not fn(caps):
            return None
        return bool(caps[6] and caps[8] and caps[22] != 1)
    except Exception:
        return None
"""

# PowerShell twin of the probe above; ``Get-AllyHibernateAvailable`` returns $true, $false or $null.
HIBERNATE_AVAILABLE_PS_FUNCTION = r"""
function Get-AllyHibernateAvailable {
    $hibKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\Power'
    $hibEnabled = (Get-ItemProperty $hibKey -Name HibernateEnabled -ErrorAction SilentlyContinue).HibernateEnabled
    if ($null -ne $hibEnabled -and [int]$hibEnabled -eq 0) { return $false }
    try {
        if (-not ('AllyCompanion.PowerCaps' -as [type])) {
            Add-Type -Namespace AllyCompanion -Name PowerCaps -MemberDefinition (
                '[DllImport("powrprof.dll")] public static extern byte GetPwrCapabilities([Out] byte[] caps);'
            )
        }
        $caps = New-Object byte[] 256
        if ([AllyCompanion.PowerCaps]::GetPwrCapabilities($caps) -eq 0) { return $null }
        return [bool]($caps[6] -ne 0 -and $caps[8] -ne 0 -and $caps[22] -ne 1)
    } catch {
        return $null
    }
}
"""

# Shared by every preset script: fail-closed backup reads, atomic writes and checked powercfg access.
PRESET_BACKUP_PS_HELPERS = r"""
function Read-AllyPresetBackup([string]$path) {
    if (-not (Test-Path -LiteralPath $path)) { return $null }
    $obj = $null
    try { $obj = [System.IO.File]::ReadAllText($path) | ConvertFrom-Json } catch { $obj = $null }
    if ($obj -isnot [System.Management.Automation.PSCustomObject]) {
        throw "The saved preset backup $path is unreadable, so no power settings were changed. Rename that file to keep a copy, check your power settings by hand, then try again."
    }
    return $obj
}
function Save-AllyPresetBackup([string]$path, $obj) {
    $bytes = (New-Object System.Text.UTF8Encoding($false)).GetBytes(($obj | ConvertTo-Json -Depth 6))
    $tmp = "$path.$PID.tmp"
    $stream = New-Object System.IO.FileStream($tmp, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write)
    try { $stream.Write($bytes, 0, $bytes.Length); $stream.Flush($true) } finally { $stream.Dispose() }
    if (Test-Path -LiteralPath $path) {
        [System.IO.File]::Replace($tmp, $path, [NullString]::Value)
    } else {
        [System.IO.File]::Move($tmp, $path)
    }
}
function Get-AllyPowerSchemeGuids {
    $listOut = @(powercfg /list 2>$null) -join "`n"
    $found = New-Object System.Collections.Generic.List[string]
    foreach ($m in [regex]::Matches($listOut, '([0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})')) {
        $g = $m.Groups[1].Value.ToLowerInvariant()
        if (-not $found.Contains($g)) { $found.Add($g) }
    }
    if ($found.Count -eq 0) { throw "Could not list Windows power plans, so no power settings were changed." }
    return $found.ToArray()
}
function Get-AllyPowerIndexPair([string]$guid, [string]$sub, [string]$setting) {
    $qOut = @(powercfg /qh $guid $sub $setting 2>$null) -join "`n"
    $hexMatches = @([regex]::Matches($qOut, '0x([0-9a-fA-F]{8})'))
    if ($hexMatches.Count -lt 2) {
        throw "Could not read the current value of $setting for power plan $guid, so it was not changed."
    }
    return @{
        ac = [Convert]::ToInt32($hexMatches[$hexMatches.Count - 2].Groups[1].Value, 16)
        dc = [Convert]::ToInt32($hexMatches[$hexMatches.Count - 1].Groups[1].Value, 16)
    }
}
function Add-AllyPresetBaseline($bak, [string]$propName, [string[]]$guids, [string]$sub, [string]$setting) {
    $saved = if ($bak.PSObject.Properties[$propName] -and $bak.$propName) { $bak.$propName } else { [pscustomobject]@{} }
    foreach ($guid in $guids) {
        if ($saved.PSObject.Properties[$guid]) { continue }
        $pair = Get-AllyPowerIndexPair $guid $sub $setting
        $entry = [pscustomobject]@{ dc = $pair.dc; ac = $pair.ac }
        $saved | Add-Member -NotePropertyName $guid -NotePropertyValue $entry -Force
    }
    $bak | Add-Member -NotePropertyName $propName -NotePropertyValue $saved -Force
}
function Restore-AllyPowerValue([string]$guid, [string]$sub, [string]$setting, [string]$side, [int]$appValue, $savedValue) {
    if ($null -eq $savedValue) { return 0 }
    $target = [int]$savedValue
    $current = (Get-AllyPowerIndexPair $guid $sub $setting).$side
    if ($current -ne $appValue -or $current -eq $target) { return 0 }
    if ($side -eq 'dc') {
        powercfg /setdcvalueindex $guid $sub $setting $target | Out-Null
    } else {
        powercfg /setacvalueindex $guid $sub $setting $target | Out-Null
    }
    if ($LASTEXITCODE -ne 0) { throw "powercfg failed restoring the $side value of $setting for power plan $guid (exit $LASTEXITCODE)." }
    return 1
}
"""

_QUERY_HIBERNATE_PS = (
    HIBERNATE_AVAILABLE_PS_FUNCTION
    + "\n@{ hibernate_available = (Get-AllyHibernateAvailable) } | ConvertTo-Json -Compress\n"
)

HIBERNATE_UNAVAILABLE_MESSAGE = (
    "Hibernate is turned off on this handheld, so in a bag it could wake up and get hot. Shut it down before you "
    "pack it. To turn hibernate on, open PowerShell as administrator on the handheld and run: powercfg /hibernate on"
)
HIBERNATE_UNKNOWN_MESSAGE = (
    "Could not check whether this handheld can hibernate. Shut it down before you pack it."
)

_BATTERY_AND_SLEEP_REMOTE_PY = HIBERNATE_PROBE_REMOTE_PY + r"""
import ctypes
from ctypes import wintypes
import json
import os
import re
import shutil
import subprocess
import tempfile

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SUB_SLEEP = "238c9fa8-0aad-41ed-83f4-97be242c8f20"
RTCWAKE = "bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d"


def _run_text(cmd, timeout=10):
    try:
        resolved = shutil.which(cmd[0]) if cmd else None
        eff_cmd = [resolved, *cmd[1:]] if resolved else cmd
        proc = subprocess.run(
            eff_cmd,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            creationflags=CREATE_NO_WINDOW,
        )
        return proc.returncode, (proc.stdout or ""), (proc.stderr or "")
    except Exception as exc:
        return 1, "", str(exc)


def _decode_xml_bytes(raw_bytes):
    if not raw_bytes:
        return ""
    if raw_bytes.startswith(b"\xff\xfe") or raw_bytes.startswith(b"\xfe\xff"):
        return raw_bytes.decode("utf-16", errors="replace")
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return raw_bytes[3:].decode("utf-8", errors="replace")
    return raw_bytes.decode("utf-8", errors="replace")


def _collect_battery_xml():
    fd, tmp_path = tempfile.mkstemp(prefix="ally_battery_", suffix=".xml")
    os.close(fd)
    try:
        rc, out, err = _run_text(
            ["powercfg", "/batteryreport", "/xml", "/output", tmp_path],
            timeout=15,
        )
        raw_bytes = b""
        if os.path.isfile(tmp_path):
            with open(tmp_path, "rb") as fh:
                raw_bytes = fh.read()
        xml_txt = _decode_xml_bytes(raw_bytes)
        if not xml_txt.strip() and rc != 0:
            return "", (err or out or f"powercfg /batteryreport exited with {rc}").strip()
        return xml_txt, ""
    except Exception as exc:
        return "", str(exc)
    finally:
        try:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass


def _collect_live_battery():
    sys_pct = None
    sys_ac = None
    if os.name == "nt" and hasattr(ctypes, "windll"):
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
                    sys_pct = int(pwr.BatteryLifePercent)
                if pwr.ACLineStatus in (0, 1):
                    sys_ac = bool(pwr.ACLineStatus == 1)
        except Exception:
            pass

    wmi_pct = None
    wmi_status = None
    ps_cmd = (
        "$ProgressPreference = 'SilentlyContinue'; "
        "Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue "
        "| Select-Object EstimatedChargeRemaining, BatteryStatus "
        "| ConvertTo-Json -Compress"
    )
    rc, out, _ = _run_text(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
        timeout=8,
    )
    if rc == 0 and out.strip():
        try:
            parsed = json.loads(out)
            if isinstance(parsed, list):
                parsed = parsed[0] if parsed else {}
            if isinstance(parsed, dict):
                if parsed.get("EstimatedChargeRemaining") is not None:
                    wmi_pct = int(parsed["EstimatedChargeRemaining"])
                if parsed.get("BatteryStatus") is not None:
                    wmi_status = int(parsed["BatteryStatus"])
        except Exception:
            pass

    return (
        {"estimated_charge_remaining": wmi_pct, "battery_status": wmi_status},
        {"battery_percent": sys_pct, "on_ac": sys_ac},
    )


def _collect_power_button_state():
    _, list_out, _ = _run_text(["powercfg", "/list"], timeout=5)
    schemes = []
    for match in re.finditer(r"([0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})", list_out):
        guid = match.group(1).lower()
        if guid not in schemes:
            schemes.append(guid)

    targets = schemes if schemes else ["SCHEME_CURRENT"]
    # An unreadable plan list can never prove an "all plans" claim.
    all_hib = bool(schemes)
    all_rtcwake_off = bool(schemes)
    cur_dc = None
    cur_ac = None

    _, cur_pbtn_out, _ = _run_text(
        ["powercfg", "/qh", "SCHEME_CURRENT", "SUB_BUTTONS", "PBUTTONACTION"],
        timeout=5,
    )
    cur_hex = re.findall(r"0x([0-9a-fA-F]{8})", cur_pbtn_out)
    if len(cur_hex) >= 2:
        cur_ac = int(cur_hex[-2], 16)
        cur_dc = int(cur_hex[-1], 16)

    for guid in targets:
        _, q_out, _ = _run_text(["powercfg", "/qh", guid, "SUB_BUTTONS", "PBUTTONACTION"], timeout=5)
        hex_vals = re.findall(r"0x([0-9a-fA-F]{8})", q_out)
        if len(hex_vals) >= 2:
            ac_v = int(hex_vals[-2], 16)
            dc_v = int(hex_vals[-1], 16)
            if cur_dc is None:
                cur_ac = ac_v
                cur_dc = dc_v
            if ac_v != 2 or dc_v != 2:
                all_hib = False
        else:
            all_hib = False

        _, rtc_q_out, _ = _run_text(["powercfg", "/qh", guid, SUB_SLEEP, RTCWAKE], timeout=5)
        rtc_vals = re.findall(r"0x([0-9a-fA-F]{8})", rtc_q_out)
        if len(rtc_vals) >= 2:
            if int(rtc_vals[-1], 16) != 0:
                all_rtcwake_off = False
        else:
            all_rtcwake_off = False

    return {
        "scheme_count": len(schemes),
        "all_schemes_hibernate": all_hib,
        "all_schemes_rtcwake_disabled": all_rtcwake_off,
        "dc_index": cur_dc,
        "ac_index": cur_ac,
    }


xml_text, xml_err = _collect_battery_xml()
win32_bat, sys_pwr = _collect_live_battery()
_, lastwake_out, _ = _run_text(["powercfg", "/lastwake"], timeout=6)
waketimers_rc, waketimers_out, _ = _run_text(["powercfg", "/waketimers"], timeout=6)
_, requests_out, _ = _run_text(["powercfg", "/requests"], timeout=6)
_, rtcwake_out, _ = _run_text(
    ["powercfg", "/qh", "SCHEME_CURRENT", SUB_SLEEP, RTCWAKE],
    timeout=6,
)
pbtn = _collect_power_button_state()

print(json.dumps({
    "battery_report_xml": xml_text,
    "battery_report_error": xml_err,
    "win32_battery": win32_bat,
    "system_power": sys_pwr,
    "lastwake_raw": lastwake_out,
    "waketimers_raw": waketimers_out,
    "waketimers_ok": waketimers_rc == 0,
    "hibernate_available": _probe_hibernate_available(),
    "requests_raw": requests_out,
    "rtcwake_qh_raw": rtcwake_out,
    "all_schemes_rtcwake_disabled": pbtn["all_schemes_rtcwake_disabled"],
    "power_button": pbtn,
}))
"""


def _safe_positive_int(raw_text: str | None) -> int | None:
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return None
    try:
        val = int(cleaned)
    except ValueError:
        return None
    return val if val > 0 else None


def parse_battery_report_xml(xml_text: str) -> dict[str, Any]:
    """Parse Windows ``powercfg /batteryreport /xml`` output with namespace stripping.

    When ``<CycleCount>`` is ``0``, negative, or empty, ``cycle_count`` is returned as
    ``None`` so user interfaces do not render a misleading ``0 cycles`` label on
    controllers that omit cycle telemetry.
    """
    empty_result: dict[str, Any] = {
        "battery_id": "",
        "chemistry": "",
        "design_capacity_mwh": None,
        "full_charge_capacity_mwh": None,
        "health_pct": None,
        "wear_pct": None,
        "cycle_count": None,
    }
    cleaned = (xml_text or "").lstrip("\ufeff").strip()
    if not cleaned:
        return empty_result
    if "<!ENTITY" in cleaned.upper():
        raise ValueError("XML entity declarations are not permitted in battery reports.")

    try:
        root = ET.fromstring(cleaned)
    except ET.ParseError:
        return empty_result

    for elem in root.iter():
        if "}" in elem.tag:
            elem.tag = elem.tag.split("}", 1)[1]

    batteries_node = root.find("Batteries")
    candidates = (
        list(batteries_node.findall("Battery"))
        if batteries_node is not None
        else list(root.findall(".//Battery"))
    )
    if not candidates:
        return empty_result

    chosen = candidates[0]
    for cand in candidates:
        if _safe_positive_int(cand.findtext("DesignCapacity")) is not None:
            chosen = cand
            break

    battery_id = (chosen.findtext("Id") or "").strip()
    chemistry = (chosen.findtext("Chemistry") or "").strip()
    design_mwh = _safe_positive_int(chosen.findtext("DesignCapacity"))
    full_mwh = _safe_positive_int(chosen.findtext("FullChargeCapacity"))
    cycle_count = _safe_positive_int(chosen.findtext("CycleCount"))

    health_pct: float | None = None
    wear_pct: float | None = None
    if design_mwh is not None and design_mwh > 0 and full_mwh is not None:
        raw_ratio = 100.0 * float(full_mwh) / float(design_mwh)
        health_pct = round(raw_ratio, 1)
        wear_pct = round(max(0.0, 100.0 - raw_ratio), 1)

    return {
        "battery_id": battery_id,
        "chemistry": chemistry,
        "design_capacity_mwh": design_mwh,
        "full_charge_capacity_mwh": full_mwh,
        "health_pct": health_pct,
        "wear_pct": wear_pct,
        "cycle_count": cycle_count,
    }


def parse_waketimers_output(raw_text: str) -> list[dict[str, Any]]:
    """Parse ``powercfg /waketimers`` text into structured wake-timer descriptors."""
    text = (raw_text or "").strip()
    if not text or "no active wake timers" in text.lower():
        return []

    timers: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        header_match = _TIMER_HEADER_RE.match(line) or _LOCALIZED_TIMER_HEADER_RE.search(line)
        if header_match:
            if current is not None:
                timers.append(current)
            owner_type = (header_match.group("owner_type") or "").strip()
            owner = header_match.group("owner").strip()
            expires = (header_match.groupdict().get("expires") or "").strip()
            combined_low = f"{owner_type} {owner}".lower()
            current = {
                "owner_type": owner_type,
                "owner": owner,
                "expires_raw": expires,
                "reason": "",
                "is_windows_update": any(m in combined_low for m in WINDOWS_UPDATE_WAKE_MARKERS),
                "raw": line,
            }
            continue

        if current is not None:
            if line.lower().startswith("reason:"):
                reason_val = line.split(":", 1)[1].strip()
                current["reason"] = reason_val
            elif current["reason"]:
                current["reason"] = f"{current['reason']} {line}"
            else:
                current["reason"] = line
            current["raw"] = current["raw"] + "\n  " + line
            reason_low = f"{current['owner']} {current['reason']}".lower()
            if any(m in reason_low for m in WINDOWS_UPDATE_WAKE_MARKERS):
                current["is_windows_update"] = True

    if current is not None:
        timers.append(current)
    return timers


def parse_lastwake_output(raw_text: str) -> dict[str, Any]:
    """Parse ``powercfg /lastwake`` output into wake history count, type, and summary."""
    text = (raw_text or "").strip()
    if not text:
        return {
            "wake_history_count": 0,
            "wake_source_count": 0,
            "source_type": "",
            "summary": "No recent wake source recorded.",
            "raw": "",
        }

    hist_match = re.search(r"Wake History Count\s*-\s*(\d+)", text, re.IGNORECASE)
    src_match = re.search(r"Wake Source Count\s*-\s*(\d+)", text, re.IGNORECASE)
    type_match = re.search(r"Type:\s*(.+)", text, re.IGNORECASE)
    owner_match = re.search(r"Owner:\s*(.+)", text, re.IGNORECASE)
    friendly_match = re.search(r"Friendly Name:\s*(.+)", text, re.IGNORECASE)

    hist_count = int(hist_match.group(1)) if hist_match else 0
    src_count = int(src_match.group(1)) if src_match else 0
    source_type = type_match.group(1).strip() if type_match else ""
    detail = (
        (owner_match.group(1).strip() if owner_match else "")
        or (friendly_match.group(1).strip() if friendly_match else "")
    )

    if not detail and source_type:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        for idx, ln in enumerate(lines):
            if ln.lower().startswith("type:") and idx + 1 < len(lines):
                candidate = lines[idx + 1]
                if not candidate.lower().startswith(("wake ", "info:")):
                    detail = candidate
                    break

    if hist_count == 0 or src_count == 0:
        summary = "Windows has no record of it waking by itself."
    elif source_type and detail:
        summary = f"{source_type}: {detail}"
    elif source_type:
        summary = source_type
    else:
        summary = "Wake event recorded."

    return {
        "wake_history_count": hist_count,
        "wake_source_count": src_count,
        "source_type": source_type,
        "detail": detail,
        "summary": summary,
        "raw": text,
    }


def parse_power_requests_output(raw_text: str) -> dict[str, Any]:
    """Parse ``powercfg /requests`` output into active sleep-blocking requests by category."""
    categories: dict[str, list[str]] = {sec.lower(): [] for sec in _REQUEST_SECTIONS}
    text = (raw_text or "").strip()
    current_section: str | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        upper_no_colon = line.rstrip(":").strip().upper()
        if line.endswith(":") and upper_no_colon in _REQUEST_SECTIONS:
            current_section = upper_no_colon.lower()
            continue
        if current_section is None:
            continue
        if line.lower() in ("none.", "none"):
            continue
        categories[current_section].append(line)

    active_items = [item for entries in categories.values() for item in entries]
    return {
        "categories": categories,
        "active_count": len(active_items),
        "has_active_requests": bool(active_items),
    }


def parse_powercfg_qh_indices(raw_text: str) -> dict[str, int | None]:
    """Extract Current AC and DC Power Setting Index integers from ``powercfg /qh`` output."""
    text = (raw_text or "").strip()
    if not text:
        return {"ac_index": None, "dc_index": None}

    ac_match = re.search(r"Current AC Power Setting Index:\s*0x([0-9a-fA-F]+)", text, re.IGNORECASE)
    dc_match = re.search(r"Current DC Power Setting Index:\s*0x([0-9a-fA-F]+)", text, re.IGNORECASE)
    if ac_match and dc_match:
        return {
            "ac_index": int(ac_match.group(1), 16),
            "dc_index": int(dc_match.group(1), 16),
        }

    hex_vals = re.findall(r"0x([0-9a-fA-F]{8})", text)
    if len(hex_vals) >= 2:
        return {
            "ac_index": int(hex_vals[-2], 16),
            "dc_index": int(hex_vals[-1], 16),
        }
    return {"ac_index": None, "dc_index": None}


def query_hibernate_available(transport: HandheldTransport, *, timeout: int = 15) -> bool | None:
    """Return whether Windows can hibernate right now, or ``None`` when that could not be determined."""
    try:
        res = transport.run_powershell(_QUERY_HIBERNATE_PS, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if not res.ok:
        return None
    try:
        parsed = json.loads(res.stdout or "")
    except json.JSONDecodeError:
        return None
    value = parsed.get("hibernate_available") if isinstance(parsed, dict) else None
    return value if isinstance(value, bool) else None


def evaluate_bag_safety(
    *,
    power_button_hibernate: bool,
    rtcwake_dc_index: int | None,
    wake_timers: list[dict[str, Any]] | None,
    all_schemes_rtcwake_disabled: bool | None = None,
    hibernate_available: bool | None = None,
) -> tuple[str, str]:
    """Classify bag/case sleep protection as ``protected`` or ``attention`` with plain advice.

    Every input must be known: ``None`` means "could not be read" and never yields ``protected``.
    """
    if hibernate_available is False:
        return "attention", HIBERNATE_UNAVAILABLE_MESSAGE

    timers_unreadable = wake_timers is None
    wake_timers = wake_timers or []
    all_rtcwake_off = rtcwake_dc_index == 0 and all_schemes_rtcwake_disabled is True
    if power_button_hibernate and all_rtcwake_off:
        if hibernate_available is None:
            return "attention", HIBERNATE_UNKNOWN_MESSAGE
        if timers_unreadable:
            return (
                "attention",
                (
                    "Your settings keep it asleep in a bag, but Windows did not say whether anything else plans to "
                    "wake it. That usually needs administrator permission."
                ),
            )
        return (
            "protected",
            (
                "The power button turns it fully off, and nothing can wake it on battery."
            ),
        )

    has_wu_timer = any(bool(t.get("is_windows_update")) for t in wake_timers)
    has_any_timer = bool(wake_timers)

    if has_wu_timer and not all_rtcwake_off:
        if not power_button_hibernate:
            return (
                "attention",
                (
                    "Windows Update plans to wake it, and the power button only puts it to sleep. Under Power "
                    "Settings, turn on the power button setting and Stop it waking in a bag."
                ),
            )
        return (
            "attention",
            (
                "Windows Update plans to wake it. Choose Stop it waking in a bag."
            ),
        )

    if has_any_timer and not all_rtcwake_off:
        return (
            "attention",
            (
                "Something on the handheld plans to wake it. Choose Stop it waking in a bag."
            ),
        )

    if not power_button_hibernate and not all_rtcwake_off:
        return (
            "attention",
            (
                "The power button only puts it to sleep, and Windows may wake it. Under Power Settings, turn on the "
                "power button setting and Stop it waking in a bag."
            ),
        )

    if not power_button_hibernate:
        return (
            "attention",
            (
                "The power button only puts it to sleep, so a bump can wake it. Under Power Settings, turn on "
                "Power button turns it fully off."
            ),
        )

    if rtcwake_dc_index == 0 and all_schemes_rtcwake_disabled is False:
        return (
            "attention",
            (
                "Windows can still wake it if the power mode changes. Choose Stop it waking in a bag to cover every mode."
            ),
        )

    if rtcwake_dc_index is None or (rtcwake_dc_index == 0 and all_schemes_rtcwake_disabled is None):
        return (
            "attention",
            (
                "Could not check whether Windows may wake it. Shut it down before you pack it."
            ),
        )

    return (
        "attention",
        (
            "Windows may still wake it for updates. Choose Stop it waking in a bag."
        ),
    )


def get_battery_and_sleep_diagnostics(
    transport: HandheldTransport,
    *,
    timeout: int = 30,
    battery_care_range: tuple[int, int] = (78, 81),
) -> dict[str, Any]:
    """Collect battery wear, charge state, wake timers, and bag-safe sleep status in one call.

    Args:
        transport: Active handheld transport (SSH or local Windows).
        timeout: Subprocess execution timeout in seconds for the batched diagnostic script.
        battery_care_range: Inclusive ``(min_pct, max_pct)`` AC charge window indicating an
            active 80% battery charge limit (such as ASUS Battery Care Mode).
    """
    res = transport.run_python(_BATTERY_AND_SLEEP_REMOTE_PY, timeout=timeout)
    collected_at = local_iso_now()

    raw: dict[str, Any] = {}
    if res.ok and res.stdout.strip():
        try:
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                raw = parsed
        except json.JSONDecodeError:
            raw = {}

    xml_info = parse_battery_report_xml(str(raw.get("battery_report_xml") or ""))

    wmi_bat = raw.get("win32_battery") if isinstance(raw.get("win32_battery"), dict) else {}
    sys_pwr = raw.get("system_power") if isinstance(raw.get("system_power"), dict) else {}

    est_pct: int | None = None
    if wmi_bat.get("estimated_charge_remaining") is not None:
        try:
            est_pct = int(wmi_bat["estimated_charge_remaining"])
        except (TypeError, ValueError):
            est_pct = None
    if est_pct is None and sys_pwr.get("battery_percent") is not None:
        try:
            est_pct = int(sys_pwr["battery_percent"])
        except (TypeError, ValueError):
            est_pct = None

    bat_status_code: int | None = None
    if wmi_bat.get("battery_status") is not None:
        try:
            bat_status_code = int(wmi_bat["battery_status"])
        except (TypeError, ValueError):
            bat_status_code = None

    on_ac: bool | None = None
    if isinstance(sys_pwr.get("on_ac"), bool):
        on_ac = sys_pwr["on_ac"]
    elif bat_status_code in _AC_BATTERY_STATUS_CODES:
        on_ac = True
    elif bat_status_code in _DC_BATTERY_STATUS_CODES:
        on_ac = False

    if bat_status_code is not None and bat_status_code in _BATTERY_STATUS_LABELS:
        bat_status_label = _BATTERY_STATUS_LABELS[bat_status_code]
    elif on_ac is True:
        bat_status_label = "Plugged in"
    elif on_ac is False:
        bat_status_label = "On battery"
    else:
        bat_status_label = "Unknown"

    low_bound, high_bound = int(battery_care_range[0]), int(battery_care_range[1])
    battery_care_80_likely = bool(
        on_ac is True and est_pct is not None and low_bound <= est_pct <= high_bound
    )
    calibration_note = (
        "Charging seems to stop near 80%, which helps the battery last. The health figure can drift "
        "a little until you charge to 100% once in a while."
        if battery_care_80_likely
        else ""
    )

    waketimers_raw = str(raw.get("waketimers_raw") or "")
    wake_timers = parse_waketimers_output(waketimers_raw)
    wake_timers_readable = bool(raw.get("waketimers_ok", bool(waketimers_raw.strip())))
    raw_hibernate = raw.get("hibernate_available")
    hibernate_available = raw_hibernate if isinstance(raw_hibernate, bool) else None
    last_wake = parse_lastwake_output(str(raw.get("lastwake_raw") or ""))
    power_requests = parse_power_requests_output(str(raw.get("requests_raw") or ""))
    rtcwake_indices = parse_powercfg_qh_indices(str(raw.get("rtcwake_qh_raw") or ""))

    rtcwake_dc = rtcwake_indices["dc_index"]
    rtcwake_ac = rtcwake_indices["ac_index"]
    rtcwake_dc_mode = RTCWAKE_INDEX_LABELS.get(rtcwake_dc, "unknown") if rtcwake_dc is not None else "unknown"
    rtcwake_ac_mode = RTCWAKE_INDEX_LABELS.get(rtcwake_ac, "unknown") if rtcwake_ac is not None else "unknown"

    pbtn_raw = raw.get("power_button") if isinstance(raw.get("power_button"), dict) else {}
    if "all_schemes_hibernate" in pbtn_raw:
        power_button_hibernate = bool(pbtn_raw.get("all_schemes_hibernate"))
    elif pbtn_raw.get("dc_index") is not None:
        power_button_hibernate = int(pbtn_raw["dc_index"]) == 2
    else:
        power_button_hibernate = False

    if "all_schemes_rtcwake_disabled" in raw and raw.get("all_schemes_rtcwake_disabled") is not None:
        all_schemes_rtcwake_off: bool | None = bool(raw.get("all_schemes_rtcwake_disabled"))
    elif (
        "all_schemes_rtcwake_disabled" in pbtn_raw
        and pbtn_raw.get("all_schemes_rtcwake_disabled") is not None
    ):
        all_schemes_rtcwake_off = bool(pbtn_raw.get("all_schemes_rtcwake_disabled"))
    else:
        all_schemes_rtcwake_off = None

    bag_status, bag_explanation = evaluate_bag_safety(
        power_button_hibernate=power_button_hibernate,
        rtcwake_dc_index=rtcwake_dc,
        wake_timers=wake_timers if wake_timers_readable else None,
        all_schemes_rtcwake_disabled=all_schemes_rtcwake_off,
        hibernate_available=hibernate_available,
    )
    has_wu_timer = any(bool(t.get("is_windows_update")) for t in wake_timers)

    battery_summary = {
        "battery_id": xml_info["battery_id"],
        "chemistry": xml_info["chemistry"],
        "design_capacity_mwh": xml_info["design_capacity_mwh"],
        "full_charge_capacity_mwh": xml_info["full_charge_capacity_mwh"],
        "health_pct": xml_info["health_pct"],
        "wear_pct": xml_info["wear_pct"],
        "cycle_count": xml_info["cycle_count"],
        "estimated_charge_remaining": est_pct,
        "battery_status": bat_status_code,
        "battery_status_label": bat_status_label,
        "on_ac": on_ac,
        "battery_care_80_likely": battery_care_80_likely,
        "calibration_note": calibration_note,
    }
    sleep_summary = {
        "bag_safety_status": bag_status,
        "bag_safety_explanation": bag_explanation,
        "hibernate_available": hibernate_available,
        "power_button_hibernate": power_button_hibernate,
        "all_schemes_rtcwake_disabled": bool(all_schemes_rtcwake_off),
        "rtcwake_dc_index": rtcwake_dc,
        "rtcwake_ac_index": rtcwake_ac,
        "rtcwake_dc_mode": rtcwake_dc_mode,
        "rtcwake_ac_mode": rtcwake_ac_mode,
        "wake_timers": wake_timers,
        "wake_timers_readable": wake_timers_readable,
        "has_windows_update_wake_timer": has_wu_timer,
        "last_wake": last_wake,
        "power_requests": power_requests,
    }

    error_msg = ""
    if not res.ok or not raw:
        error_msg = (res.stderr or "Could not collect battery and sleep diagnostics.").strip()
    elif raw.get("battery_report_error"):
        error_msg = str(raw["battery_report_error"]).strip()

    return {
        "ok": bool(res.ok and raw),
        "collected_at": collected_at,
        "error": error_msg,
        **battery_summary,
        **sleep_summary,
        "battery": battery_summary,
        "sleep": sleep_summary,
    }


def get_bag_safe_wake_preset_spec() -> dict[str, Any]:
    """Return the ``bag_safe_wake_guard`` definition and PowerShell hooks for ``presets.py``."""
    apply_ps = PRESET_BACKUP_PS_HELPERS + rf"""
$ErrorActionPreference = 'Stop'
$subSleep = '{SUB_SLEEP_GUID}'
$rtcWake = '{RTCWAKE_GUID}'
$bakDir = Join-Path $env:USERPROFILE '.ally-companion'
New-Item -ItemType Directory -Path $bakDir -Force | Out-Null
$bakFile = Join-Path $bakDir 'preset_backup.json'
$bak = Read-AllyPresetBackup $bakFile
if ($null -eq $bak) {{ $bak = [pscustomobject]@{{}} }}

$guids = @(Get-AllyPowerSchemeGuids)
Add-AllyPresetBaseline $bak 'schemes_rtcwake' $guids $subSleep $rtcWake
Save-AllyPresetBackup $bakFile $bak

foreach ($guid in $guids) {{
    powercfg /setdcvalueindex $guid $subSleep $rtcWake 0 | Out-Null
    if ($LASTEXITCODE -ne 0) {{ throw "powercfg failed disabling battery wake timers for scheme $guid (exit $LASTEXITCODE)." }}
}}
powercfg /setactive SCHEME_CURRENT | Out-Null
if ($LASTEXITCODE -ne 0) {{ throw "powercfg failed applying active power scheme (exit $LASTEXITCODE)." }}
Write-Output "Disabled battery wake timers across $($guids.Count) power plan(s) (reversible via Restore Saved Power Settings)."
"""

    # The guard only ever writes the battery (DC) index, so only that index is put back, and only
    # where a value was recorded and the guard's value (0) is still in place.
    restore_ps_snippet = rf"""
$subSleep = '{SUB_SLEEP_GUID}'
$rtcWake = '{RTCWAKE_GUID}'
if ($bak.PSObject.Properties['schemes_rtcwake'] -and $bak.schemes_rtcwake) {{
    foreach ($savedRtc in @($bak.schemes_rtcwake.PSObject.Properties)) {{
        if (-not ($guids -contains $savedRtc.Name) -and $savedRtc.Name -ne 'SCHEME_CURRENT') {{ continue }}
        $restoredCount += Restore-AllyPowerValue $savedRtc.Name $subSleep $rtcWake 'dc' 0 $savedRtc.Value.dc
    }}
}}
"""

    return {
        "preset_id": "bag_safe_wake_guard",
        "preset_definition": {
            "title": "Stop it waking in a bag",
            "summary": (
                "While unplugged, Windows can no longer wake the handheld for updates or maintenance. "
                "This saves battery and stops it getting hot inside a bag."
            ),
            "default_description": (
                "Restore puts back the battery wake timer setting saved for each power plan "
                "before this guard was applied."
            ),
            "category": "recommended",
            "requires_admin": False,
        },
        "sub_sleep_guid": SUB_SLEEP_GUID,
        "rtcwake_guid": RTCWAKE_GUID,
        "apply_dc_index": 0,
        "restore_default_dc_index": 2,
        "restore_default_ac_index": 2,
        "backup_property": "schemes_rtcwake",
        "apply_powershell_script": apply_ps.strip(),
        "restore_powershell_snippet": restore_ps_snippet.strip(),
    }
