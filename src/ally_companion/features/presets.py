"""Reversible opt-in Windows handheld power presets with restore of the values saved before them."""

from __future__ import annotations

import json

from ..safety import lost_connection
from ..transport.base import HandheldTransport
from .battery import (
    HIBERNATE_AVAILABLE_PS_FUNCTION,
    HIBERNATE_UNAVAILABLE_MESSAGE,
    HIBERNATE_UNKNOWN_MESSAGE,
    PRESET_BACKUP_PS_HELPERS,
    get_bag_safe_wake_preset_spec,
    query_hibernate_available,
)

_BAG_SAFE_WAKE_SPEC = get_bag_safe_wake_preset_spec()

PRESET_DEFINITIONS = {
    "hibernate_on_power_button": {
        "title": "Power button turns it fully off (hibernate)",
        "summary": (
            "Pressing the power button saves what you were doing and uses no battery, instead of sleeping. "
            "It takes a little longer to start again."
        ),
        "default_description": "Restore puts back the power button action saved for each power plan before this change.",
        "category": "recommended",
        "requires_admin": False,
    },
    "bag_safe_wake_guard": _BAG_SAFE_WAKE_SPEC["preset_definition"],
    "disable_fast_startup": {
        "title": "Turn off Windows Fast Startup",
        "summary": "Shutting down clears everything, which can fix odd problems after a restart. Starting takes slightly longer.",
        "default_description": "Restore puts back the Fast Startup setting saved before this change.",
        "category": "advanced",
        "requires_admin": True,
    },
}

_UNDO = "To undo it, choose Restore Saved Power Settings."
DONE_MESSAGES = {
    "hibernate_on_power_button": f"The power button now turns the handheld fully off. {_UNDO}",
    "bag_safe_wake_guard": f"Windows no longer wakes the handheld while it is on battery. {_UNDO}",
    "disable_fast_startup": f"Fast Startup is off. {_UNDO}",
}

_INSPECT_PRESETS_PS = HIBERNATE_AVAILABLE_PS_FUNCTION + r"""
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$fast = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power' -Name HiberbootEnabled -ErrorAction SilentlyContinue).HiberbootEnabled
$bakFile = Join-Path (Join-Path $env:USERPROFILE '.ally-companion') 'preset_backup.json'
$hasBackup = Test-Path -LiteralPath $bakFile
$bak = $null
if ($hasBackup) {
    try { $bak = [System.IO.File]::ReadAllText($bakFile) | ConvertFrom-Json } catch { $bak = $null }
}
$backupReadable = (-not $hasBackup) -or ($bak -is [System.Management.Automation.PSCustomObject])
$hasHbBackup = [bool]($bak -and ($null -ne $bak.hiberboot -or $bak.hiberboot_absent))
$hbDiffers = $hasHbBackup -and ($null -ne $fast) -and ([int]$fast -eq 0) -and ($bak.hiberboot_absent -or [int]$bak.hiberboot -ne 0)
$hasLegacyWifi = [bool]($bak -and $bak.PSObject.Properties['wifi_pnp'] -and $bak.wifi_pnp -and @($bak.wifi_pnp.PSObject.Properties).Count -gt 0)
$restoreRequiresAdmin = [bool]($hbDiffers -or $hasLegacyWifi)

$listOut = @(powercfg /list 2>$null) -join "`n"
$guids = New-Object System.Collections.Generic.List[string]
foreach ($m in [regex]::Matches($listOut, '([0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12})')) {
    $g = $m.Groups[1].Value.ToLowerInvariant()
    if (-not $guids.Contains($g)) { $guids.Add($g) }
}

$allHibernate = ($guids.Count -gt 0)
$allRtcWakeOff = ($guids.Count -gt 0)
$curDcIdx = ''
$subSleep = '238c9fa8-0aad-41ed-83f4-97be242c8f20'
$rtcWake = 'bd3b718a-0680-4d9d-8ab2-e1d2b4ac806d'
foreach ($guid in $guids) {
    $qOut = @(powercfg /qh $guid SUB_BUTTONS PBUTTONACTION 2>$null) -join "`n"
    $hexMatches = @([regex]::Matches($qOut, '0x([0-9a-fA-F]{8})'))
    if ($hexMatches.Count -ge 2) {
        $acHex = $hexMatches[$hexMatches.Count - 2].Groups[1].Value
        $dcHex = $hexMatches[$hexMatches.Count - 1].Groups[1].Value
        if (-not $curDcIdx) { $curDcIdx = "0x" + $dcHex.ToLowerInvariant() }
        $acVal = [Convert]::ToInt32($acHex, 16)
        $dcVal = [Convert]::ToInt32($dcHex, 16)
        if ($acVal -ne 2 -or $dcVal -ne 2) { $allHibernate = $false }
    } else {
        $allHibernate = $false
    }
    $rtcOut = @(powercfg /qh $guid $subSleep $rtcWake 2>$null) -join "`n"
    $rtcMatches = @([regex]::Matches($rtcOut, '0x([0-9a-fA-F]{8})'))
    if ($rtcMatches.Count -ge 2) {
        $rtcDcVal = [Convert]::ToInt32($rtcMatches[$rtcMatches.Count - 1].Groups[1].Value, 16)
        if ($rtcDcVal -ne 0) { $allRtcWakeOff = $false }
    } else {
        $allRtcWakeOff = $false
    }
}

@{
  is_admin = [bool]$isAdmin
  fast_startup_enabled = ($fast -eq 1)
  all_schemes_hibernate = [bool]$allHibernate
  bag_safe_wake_guard_enabled = [bool]$allRtcWakeOff
  has_backup = [bool]$hasBackup
  backup_readable = [bool]$backupReadable
  hibernate_available = (Get-AllyHibernateAvailable)
  restore_requires_admin = [bool]$restoreRequiresAdmin
  scheme_count = $guids.Count
  dc_power_button_index = $curDcIdx
} | ConvertTo-Json -Compress
"""

_PRESET_SCRIPTS = {
    "hibernate_on_power_button": HIBERNATE_AVAILABLE_PS_FUNCTION
    + PRESET_BACKUP_PS_HELPERS
    + rf"""
$ErrorActionPreference = 'Stop'
$hibAvailable = Get-AllyHibernateAvailable
if ($null -eq $hibAvailable) {{ throw "{HIBERNATE_UNKNOWN_MESSAGE} The power button was not changed." }}
if (-not $hibAvailable) {{ throw "{HIBERNATE_UNAVAILABLE_MESSAGE} The power button was not changed." }}
"""
    + r"""
$bakDir = Join-Path $env:USERPROFILE '.ally-companion'
New-Item -ItemType Directory -Path $bakDir -Force | Out-Null
$bakFile = Join-Path $bakDir 'preset_backup.json'
$bak = Read-AllyPresetBackup $bakFile
if ($null -eq $bak) { $bak = [pscustomobject]@{} }

$guids = @(Get-AllyPowerSchemeGuids)
Add-AllyPresetBaseline $bak 'schemes_pbutton' $guids 'SUB_BUTTONS' 'PBUTTONACTION'
Save-AllyPresetBackup $bakFile $bak

foreach ($guid in $guids) {
    powercfg /setdcvalueindex $guid SUB_BUTTONS PBUTTONACTION 2 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "powercfg failed setting DC power button action for scheme $guid (exit $LASTEXITCODE)." }
    powercfg /setacvalueindex $guid SUB_BUTTONS PBUTTONACTION 2 | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "powercfg failed setting AC power button action for scheme $guid (exit $LASTEXITCODE)." }
}
powercfg /setactive SCHEME_CURRENT | Out-Null
if ($LASTEXITCODE -ne 0) { throw "powercfg failed applying active power scheme (exit $LASTEXITCODE)." }
Write-Output "Power button set to Hibernate across $($guids.Count) power plan(s) (reversible via Restore Saved Power Settings)."
""",
    "bag_safe_wake_guard": _BAG_SAFE_WAKE_SPEC["apply_powershell_script"],
    "disable_fast_startup": PRESET_BACKUP_PS_HELPERS
    + r"""
$ErrorActionPreference = 'Stop'
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) { throw "Administrator permission is required to turn off Fast Startup. Right-click Launch Ally Companion.cmd and choose Run as administrator." }
$bakDir = Join-Path $env:USERPROFILE '.ally-companion'
New-Item -ItemType Directory -Path $bakDir -Force | Out-Null
$bakFile = Join-Path $bakDir 'preset_backup.json'
$bak = Read-AllyPresetBackup $bakFile
if ($null -eq $bak) { $bak = [pscustomobject]@{} }
$pwrKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power'
$cur = (Get-ItemProperty $pwrKey -Name HiberbootEnabled -ErrorAction SilentlyContinue).HiberbootEnabled
if ($null -eq $bak.hiberboot -and -not $bak.hiberboot_absent) {
    if ($null -ne $cur) {
        $bak | Add-Member -NotePropertyName hiberboot -NotePropertyValue ([int]$cur) -Force
    } else {
        $bak | Add-Member -NotePropertyName hiberboot_absent -NotePropertyValue $true -Force
    }
    Save-AllyPresetBackup $bakFile $bak
}
Set-ItemProperty -Path $pwrKey -Name HiberbootEnabled -Value 0 -Type DWord
Write-Output "Fast Startup turned off (reversible via Restore Saved Power Settings)."
""",
    # Puts back only values this app recorded, and only where the value it wrote is still in place.
    "restore_windows_defaults": PRESET_BACKUP_PS_HELPERS
    + r"""
$ErrorActionPreference = 'Stop'
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$bakFile = Join-Path (Join-Path $env:USERPROFILE '.ally-companion') 'preset_backup.json'
$bak = Read-AllyPresetBackup $bakFile
if ($null -eq $bak) {
    Write-Output "Nothing to restore: Ally Companion has no saved power settings on this handheld, so nothing was changed."
    exit 0
}

$guids = @(Get-AllyPowerSchemeGuids)
$restoredCount = 0
if ($bak.PSObject.Properties['schemes_pbutton'] -and $bak.schemes_pbutton) {
    foreach ($savedScheme in @($bak.schemes_pbutton.PSObject.Properties)) {
        if (-not ($guids -contains $savedScheme.Name) -and $savedScheme.Name -ne 'SCHEME_CURRENT') { continue }
        $restoredCount += Restore-AllyPowerValue $savedScheme.Name 'SUB_BUTTONS' 'PBUTTONACTION' 'dc' 2 $savedScheme.Value.dc
        $restoredCount += Restore-AllyPowerValue $savedScheme.Name 'SUB_BUTTONS' 'PBUTTONACTION' 'ac' 2 $savedScheme.Value.ac
    }
}
# Backups from the earliest version hold one value for whichever plan was active at the time.
if ($null -ne $bak.pbutton_dc -or $null -ne $bak.pbutton_ac) {
    foreach ($guid in $guids) {
        if ($bak.schemes_pbutton -and $bak.schemes_pbutton.PSObject.Properties[$guid]) { continue }
        $restoredCount += Restore-AllyPowerValue $guid 'SUB_BUTTONS' 'PBUTTONACTION' 'dc' 2 $bak.pbutton_dc
        $restoredCount += Restore-AllyPowerValue $guid 'SUB_BUTTONS' 'PBUTTONACTION' 'ac' 2 $bak.pbutton_ac
    }
}
"""
    + _BAG_SAFE_WAKE_SPEC["restore_powershell_snippet"]
    + r"""
if ($restoredCount -gt 0) {
    powercfg /setactive SCHEME_CURRENT | Out-Null
    if ($LASTEXITCODE -ne 0) { throw "powercfg failed applying active power scheme (exit $LASTEXITCODE)." }
}

$pwrKey = 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager\Power'
$curHb = (Get-ItemProperty $pwrKey -Name HiberbootEnabled -ErrorAction SilentlyContinue).HiberbootEnabled
$hasHiberbootBackup = [bool](($null -ne $bak.hiberboot -or $bak.hiberboot_absent) -and $null -ne $curHb -and [int]$curHb -eq 0)
if ($hasHiberbootBackup -and -not $bak.hiberboot_absent -and [int]$bak.hiberboot -eq 0) { $hasHiberbootBackup = $false }
$hasLegacyWifiBackup = [bool]($bak.PSObject.Properties['wifi_pnp'] -and $bak.wifi_pnp -and @($bak.wifi_pnp.PSObject.Properties).Count -gt 0)

if (-not $isAdmin -and ($hasHiberbootBackup -or $hasLegacyWifiBackup)) {
    foreach ($kName in @('schemes_pbutton', 'schemes_rtcwake', 'pbutton_dc', 'pbutton_ac')) {
        if ($bak.PSObject.Properties[$kName]) { $bak.PSObject.Properties.Remove($kName) }
    }
    Save-AllyPresetBackup $bakFile $bak
    throw "Saved power button and battery wake timer settings were restored, while Administrator permission is required to restore Fast Startup or legacy registry backups. Right-click Launch Ally Companion.cmd and choose Run as administrator."
}

if ($hasHiberbootBackup) {
    if ($bak.hiberboot_absent) {
        Remove-ItemProperty -Path $pwrKey -Name HiberbootEnabled
    } else {
        Set-ItemProperty -Path $pwrKey -Name HiberbootEnabled -Value ([int]$bak.hiberboot) -Type DWord
    }
    $restoredCount += 1
}

# Undo only: early versions set PnPCapabilities to 24 on Wi-Fi adapters. No current preset writes this key.
if ($hasLegacyWifiBackup) {
    $netKeys = Get-ChildItem 'HKLM:\SYSTEM\CurrentControlSet\Control\Class\{4d36e972-e325-11ce-bfc1-08002be10318}' -ErrorAction SilentlyContinue
    foreach ($k in $netKeys) {
        $savedProp = $bak.wifi_pnp.PSObject.Properties[$k.PSChildName]
        if (-not $savedProp -or $null -eq $savedProp.Value) { continue }
        $curPnp = (Get-ItemProperty -Path $k.PSPath -Name PnPCapabilities -ErrorAction SilentlyContinue).PnPCapabilities
        if ($null -eq $curPnp -or [int]$curPnp -ne 24) { continue }
        Set-ItemProperty -Path $k.PSPath -Name PnPCapabilities -Value ([int]$savedProp.Value) -Type DWord
        $restoredCount += 1
    }
}
Remove-Item -LiteralPath $bakFile -Force
Write-Output "Restored $restoredCount saved power setting(s). Settings you changed yourself since then were left alone."
""",
}


def build_preset_powershell_script(preset_id: str) -> str:
    """Return the PowerShell script for a supported preset ID or restore_windows_defaults."""
    if preset_id not in _PRESET_SCRIPTS:
        raise ValueError(f"Unknown preset: {preset_id}")
    return _PRESET_SCRIPTS[preset_id]


def inspect_presets(transport: HandheldTransport, *, timeout: int = 15) -> dict:
    """Inspect current preset status, elevation state, all-scheme hibernate status, and backup presence."""
    res = transport.run_powershell(_INSPECT_PRESETS_PS, timeout=timeout)
    raw: dict = {}
    parsed_ok = False
    if res.ok and res.stdout.strip():
        try:
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                raw = parsed
                parsed_ok = True
        except json.JSONDecodeError:
            raw = {}

    is_admin = bool(raw.get("is_admin", False))
    fast_startup_enabled = bool(raw.get("fast_startup_enabled", False))
    all_schemes_hibernate = bool(raw.get("all_schemes_hibernate", False))
    bag_safe_wake_guard_enabled = bool(raw.get("bag_safe_wake_guard_enabled", False))
    has_backup = bool(raw.get("has_backup", False))
    backup_readable = bool(raw.get("backup_readable", True))
    raw_hibernate = raw.get("hibernate_available")
    hibernate_available = raw_hibernate if isinstance(raw_hibernate, bool) else None
    restore_requires_admin = (
        bool(raw["restore_requires_admin"])
        if "restore_requires_admin" in raw
        else (not parsed_ok)
    )
    current = {
        **raw,
        "is_admin": is_admin,
        "fast_startup_enabled": fast_startup_enabled,
        "all_schemes_hibernate": all_schemes_hibernate,
        "bag_safe_wake_guard_enabled": bag_safe_wake_guard_enabled,
        "has_backup": has_backup,
        "backup_readable": backup_readable,
        "hibernate_available": hibernate_available,
        "restore_requires_admin": restore_requires_admin,
    }
    return {
        "presets": PRESET_DEFINITIONS,
        "current": current,
        "is_admin": is_admin,
        "fast_startup_enabled": fast_startup_enabled,
        "all_schemes_hibernate": all_schemes_hibernate,
        "bag_safe_wake_guard_enabled": bag_safe_wake_guard_enabled,
        "has_backup": has_backup,
        "backup_readable": backup_readable,
        "hibernate_available": hibernate_available,
        "restore_requires_admin": restore_requires_admin,
        "_parsed_ok": parsed_ok,
    }


def apply_preset(
    transport: HandheldTransport,
    preset_id: str,
    *,
    dry_run: bool = True,
    backup_dir: str = "",
    timeout: int = 25,
) -> dict:
    """Preview or apply an opt-in handheld power preset, or restore the values saved before it."""
    if preset_id == "wifi_no_power_save":
        retired_msg = (
            "Wi-Fi adapter driver registry edits have been retired so network drivers remain untouched. "
            "Use Restore Saved Power Settings if you need to roll back a saved backup from an earlier version."
        )
        if dry_run:
            return {
                "dry_run": True,
                "deprecated": True,
                "preset_id": preset_id,
                "summary": retired_msg,
            }
        return {
            "dry_run": False,
            "ok": False,
            "deprecated": True,
            "preset_id": preset_id,
            "output": retired_msg,
            "backup_note": backup_dir,
        }

    if preset_id not in (*PRESET_DEFINITIONS.keys(), "restore_windows_defaults"):
        raise ValueError(f"Unknown preset: {preset_id}")

    if dry_run:
        if preset_id == "restore_windows_defaults":
            inspected = inspect_presets(transport, timeout=min(timeout, 15))
            req_admin = bool(inspected.get("restore_requires_admin", True))
            if not inspected.get("_parsed_ok"):
                summary_copy = (
                    "The saved settings on the handheld could not be read. Restore only puts back settings that "
                    "Ally Companion saved before changing them."
                )
            elif not inspected["backup_readable"]:
                summary_copy = "The file with your saved power settings is damaged, so they can't be put back."
            elif not inspected["has_backup"]:
                summary_copy = "There is nothing to put back. Ally Companion has not changed any power settings on this handheld."
            else:
                summary_copy = (
                    "Puts back the power settings that Ally Companion saved before changing them. "
                    "Settings you changed yourself since then are left alone."
                    + (" Part of this needs administrator permission." if req_admin else "")
                )
            out_preview: dict = {
                "dry_run": True,
                "preset_id": preset_id,
                "requires_admin": req_admin,
                "summary": summary_copy,
            }
            if inspected.get("_parsed_ok"):
                out_preview["has_backup"] = inspected["has_backup"]
                out_preview["backup_readable"] = inspected["backup_readable"]
                out_preview["is_admin"] = bool(inspected.get("is_admin", False))
            return out_preview
        meta = PRESET_DEFINITIONS[preset_id]
        preview = {
            "dry_run": True,
            "preset_id": preset_id,
            "summary": f"{meta['title']}. {meta['summary']}",
            "undo_note": meta["default_description"],
            "requires_admin": bool(meta.get("requires_admin", False)),
        }
        if preset_id == "hibernate_on_power_button":
            available = query_hibernate_available(transport, timeout=min(timeout, 15))
            preview["hibernate_available"] = available
            if available is not True:
                preview["warning"] = HIBERNATE_UNAVAILABLE_MESSAGE if available is False else HIBERNATE_UNKNOWN_MESSAGE
                preview["summary"] += f" Note: {preview['warning']}"
        return preview

    script = build_preset_powershell_script(preset_id)
    res = transport.run_powershell(script, timeout=timeout)
    return {
        "dry_run": False,
        "ok": res.ok,
        "preset_id": preset_id,
        "output": (DONE_MESSAGES.get(preset_id) if res.ok else None)
        or lost_connection(res, "Some of the settings may already be changed. Choose the same preset again to be sure.")
        or (res.stdout or res.stderr).strip(),
        "backup_note": backup_dir,
    }
