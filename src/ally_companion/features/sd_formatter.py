"""Safe microSD and secondary volume exFAT-to-NTFS migration with parity-verified staging backup."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ally_companion.device_lock import device_operation
from ally_companion.jobs import JobCancelledError
from ally_companion.safety import (
    REMOTE_WIN_LONG_PATH_PREAMBLE as _REMOTE_WIN_LONG_PATH_PREAMBLE,
)
from ally_companion.safety import (
    ParityReport,
    SafetyViolationError,
    assert_safe_drive_letter,
    assert_safe_windows_target,
    parse_remote_json_result,
)
from ally_companion.safety import (
    strip_powershell_clixml as _strip_clixml,
)
from ally_companion.transport.base import HandheldTransport

DEFAULT_SD_STAGING_BUFFER_BYTES = 5 * 1024 * 1024 * 1024  # 5 GiB staging safety headroom
DEFAULT_OS_RESERVE_BYTES = 15 * 1024 * 1024 * 1024  # 15 GiB minimum free space preserved on C:
DEFAULT_SD_COPY_CHUNK_BYTES = 4 * 1024 * 1024  # 4 MiB sequential read/write chunk size
DEFAULT_SD_MIN_THROUGHPUT_BYTES_PER_SEC = 4 * 1024 * 1024  # 4 MiB/s floor for byte-scaled timeouts
DEFAULT_SD_TIMEOUT_HEADROOM_SECONDS = 1200  # 20-minute fixed overhead headroom for large cards
DEFAULT_PRE_FORMAT_FULL_SHA_MAX_BYTES = 512 * 1024 * 1024  # 512 MiB threshold for post-restore staging re-hash
AUTHENTICATED_USERS_SID = "*S-1-5-11"  # Locale-independent Windows well-known SID for Authenticated Users

BLOCKED_SD_FORMAT_PROCESSES = frozenset({
    "steam",
    "steamservice",
    "steamwebhelper",
    "es-de",
    "emulationstation",
    "retroarch",
    "eden",
    "ryujinx",
    "ludusavi",
})

CONDITIONAL_XBOX_SHELL_PROCESSES = frozenset({
    "xboxapp",
    "xboxpcapp",
})

XBOX_VOLUME_TOP_DIRS = frozenset({
    "xboxgames",
    "windowsapps",
})

_PROTECTED_GPT_TYPES = frozenset({
    "{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}",  # EFI System Partition
    "{e3c9e316-0b5c-4db8-817d-f92df00215ae}",  # Microsoft Reserved Partition
    "{de94bba4-06d1-4d40-a16a-bfd50179d6ac}",  # Windows Recovery Environment
})

# USB and PCIe/SCSI buses also carry external and internal hard drives, so these must report removable media.
_BUS_TYPES_REQUIRING_REMOVABLE_MEDIA = frozenset({"usb", "7", "scsi", "1"})

_IDENTITY_LABELS = {
    "volume_serial": "volume serial number",
    "disk_number": "disk number",
    "partition_number": "partition number",
    "total_bytes": "capacity",
}

# Released by Windows when the script's process exits. Windows ignores it on battery, hence the charger check.
_KEEP_AWAKE_SNIPPET = """
import ctypes as _ka_ct
if hasattr(_ka_ct, "windll"):
    _ka_ct.windll.kernel32.SetThreadExecutionState(0x80000001)
"""

ALLOWED_REMOVABLE_CARD_BUS_TYPES = frozenset({
    "sd",
    "mmc",
    "usb",
    "scsi",  # Realtek PCIe microSD readers report BusType=SCSI (1) with MediaType=Unspecified (0)
    "1",
    "7",
    "12",
    "13",
    "virtual",
    "filebackedvirtual",
})


def compute_effective_transfer_timeout(
    timeout: int,
    used_bytes: int,
    *,
    min_throughput_bytes_per_sec: int = DEFAULT_SD_MIN_THROUGHPUT_BYTES_PER_SEC,
    headroom_seconds: int = DEFAULT_SD_TIMEOUT_HEADROOM_SECONDS,
) -> int:
    """Scale transfer and parity timeouts with payload byte count using a conservative throughput floor."""
    eff_floor = max(1, int(min_throughput_bytes_per_sec))
    eff_bytes = max(0, int(used_bytes))
    eff_headroom = max(0, int(headroom_seconds))
    scaled = int(eff_bytes // eff_floor) + eff_headroom
    return max(int(timeout), scaled)


def _files(count: int) -> str:
    return "1 file" if count == 1 else f"{count:,} files"


@dataclass(frozen=True)
class _Watch:
    """What to tell the person while one long script runs on the handheld."""

    progress: Any
    stage: str
    message: str
    start_pct: float
    end_pct: float
    used_bytes: int
    passes: int  # how many times the script reads or writes everything
    can_stop: bool = True


_WATCH_SECONDS = 3.0


def _progress_snippet(staging_path: str, watch: _Watch | None) -> str:
    """Define ``tick(n)`` for a script: it notes the bytes handled so far, and ends the script on request."""
    if watch is None:
        return "\ndef tick(n):\n    pass\n"
    return f"""
import time as _pg_time
_pg_dir = {json.dumps(staging_path)}
_pg = {{"done": 0, "next": 0.0}}

def tick(n):
    _pg["done"] += n
    now = _pg_time.monotonic()
    if now < _pg["next"]:
        return
    _pg["next"] = now + 1.0
    if {watch.can_stop!r} and os.path.exists(lp(os.path.join(unlp(_pg_dir), "stop"))):
        raise RuntimeError("stopped")
    try:
        with open(lp(os.path.join(unlp(_pg_dir), "progress_{watch.stage}")), "w", encoding="utf-8") as fh:
            fh.write(str(_pg["done"]))
    except OSError:
        pass  # only the progress line would be missing
"""


def _run_watched(
    transport: HandheldTransport, script: str, *, timeout: int, staging_path: str, watch: _Watch | None
) -> Any:
    """Run a script that calls ``tick``, showing how far it is and passing on a request to stop."""
    if watch is None:
        return transport.run_python(script, timeout=timeout)
    box: dict[str, Any] = {}

    def _exec() -> None:
        try:
            box["result"] = transport.run_python(script, timeout=timeout)
        except BaseException as exc:  # noqa: BLE001
            box["exc"] = exc

    is_cancelled = getattr(watch.progress, "is_cancelled", None) if watch.can_stop else None
    folder = "import os\n" + _REMOTE_WIN_LONG_PATH_PREAMBLE + f"\nd = unlp({json.dumps(staging_path)})\n"
    look = folder + f"p = lp(os.path.join(d, 'progress_{watch.stage}'))\nprint(open(p).read() if os.path.isfile(p) else '')\n"
    stop = folder + "os.makedirs(lp(d), exist_ok=True)\nopen(lp(os.path.join(d, 'stop')), 'w').close()\n"
    stop_sent = False
    worker = threading.Thread(target=_exec, name="card-copy", daemon=True)
    worker.start()
    while worker.is_alive():
        worker.join(_WATCH_SECONDS)
        if not worker.is_alive():
            break
        try:
            if callable(is_cancelled) and is_cancelled():
                stop_sent = stop_sent or bool(transport.run_python(stop, timeout=30).ok)
                continue
            seen = (transport.run_python(look, timeout=30).stdout or "").strip()
            if seen.isdigit():
                part = min(1.0, int(seen) / max(1, watch.used_bytes * watch.passes))
                _report_migration_progress(
                    watch.progress,
                    pct=watch.start_pct + (watch.end_pct - watch.start_pct) * part,
                    stage=watch.stage,
                    message=watch.message,
                    bytes_done=int(watch.used_bytes * part),
                    bytes_total=watch.used_bytes,
                    allow_cancel=False,
                )
        except Exception:  # noqa: BLE001, S112
            continue  # The copy itself matters more than a missed look at it.
    if "exc" in box:
        raise box["exc"]
    if callable(is_cancelled) and is_cancelled():
        raise JobCancelledError(_STOPPED)
    return box["result"]


_STOPPED = "Stopped. The card was not changed."


def _report_migration_progress(
    progress: Any | None,
    *,
    pct: float,
    stage: str,
    message: str,
    bytes_done: int = 0,
    bytes_total: int = 0,
    allow_cancel: bool = True,
) -> None:
    """Publish migration stage updates to a ProgressReporter or callable callback."""
    if progress is None:
        return
    if allow_cancel and hasattr(progress, "raise_if_cancelled") and callable(progress.raise_if_cancelled):
        try:
            progress.raise_if_cancelled()
        except JobCancelledError as exc:
            raise JobCancelledError(_STOPPED) from exc
    if hasattr(progress, "update") and callable(progress.update):
        progress.update(
            pct=pct,
            stage=stage,
            message=message,
            bytes_done=bytes_done,
            bytes_total=bytes_total,
        )
        return
    if callable(progress):
        progress({
            "pct": pct,
            "stage": stage,
            "message": message,
            "bytes_done": bytes_done,
            "bytes_total": bytes_total,
        })


def _sanitize_volume_label(raw_label: str) -> str:
    cleaned = re.sub(r'[\x00-\x1f"\\/:*?<>|\'`$]+', "", (raw_label or "").strip())
    return cleaned[:32]


def _validate_path_allow_posix(raw_path: str) -> str:
    return assert_safe_windows_target(raw_path)


def _build_sd_preflight_ps(letter: str) -> str:
    return f"""
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'SilentlyContinue'
$Letter = '{letter}'
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
$sysDrive = (($env:SystemDrive -replace '[:\\\\/]', '')).Trim().ToUpperInvariant()
if (-not $sysDrive) {{ $sysDrive = 'C' }}

$volsOut = New-Object System.Collections.Generic.List[object]
foreach ($v in @(Get-Volume -ErrorAction SilentlyContinue | Where-Object {{ $_.DriveLetter }})) {{
    $dl = ([string]$v.DriveLetter).Trim().ToUpperInvariant()
    if ($dl) {{
        $volsOut.Add(@{{
            letter = $dl
            fs = [string]$v.FileSystem
            label = [string]$v.FileSystemLabel
            free_bytes = [int64]$v.SizeRemaining
            total_bytes = [int64]$v.Size
            drive_type = [string]$v.DriveType
            health_status = [string]$v.HealthStatus
        }})
    }}
}}

$targetVol = Get-Volume -DriveLetter $Letter -ErrorAction SilentlyContinue | Select-Object -First 1
$part = Get-Partition -DriveLetter $Letter -ErrorAction SilentlyContinue | Select-Object -First 1
$disk = $null
$physDisk = $null
if ($part -and $null -ne $part.DiskNumber) {{
    $disk = Get-Disk -Number $part.DiskNumber -ErrorAction SilentlyContinue | Select-Object -First 1
    $physDisk = Get-PhysicalDisk -DeviceNumber $part.DiskNumber -ErrorAction SilentlyContinue | Select-Object -First 1
}}

$pageFiles = @(
    Get-CimInstance Win32_PageFileUsage -ErrorAction SilentlyContinue |
        ForEach-Object {{ [string]$_.Name }}
)
$hasPagefile = $false
foreach ($pf in $pageFiles) {{
    if ($pf -and $pf.ToUpperInvariant().StartsWith(($Letter + ':'))) {{
        $hasPagefile = $true
    }}
}}
foreach ($sysFile in @('pagefile.sys', 'swapfile.sys', 'hiberfil.sys')) {{
    if (Test-Path -LiteralPath ($Letter + ':\\' + $sysFile)) {{
        $hasPagefile = $true
    }}
}}

$hasXboxDirs = (Test-Path -LiteralPath ($Letter + ':\\XboxGames')) -or (Test-Path -LiteralPath ($Letter + ':\\WindowsApps'))

$gptType = if ($part -and $part.GptType) {{ ([string]$part.GptType).ToLowerInvariant() }} else {{ '' }}
$isEfi = $false
if ($gptType -in @('{{c12a7328-f81f-11d2-ba4b-00a0c93ec93b}}', '{{e3c9e316-0b5c-4db8-817d-f92df00215ae}}', '{{de94bba4-06d1-4d40-a16a-bfd50179d6ac}}')) {{
    $isEfi = $true
}}
if (Test-Path -LiteralPath ($Letter + ':\\EFI\\Microsoft\\Boot')) {{
    $isEfi = $true
}}
$isOsVol = ($Letter -eq $sysDrive) -or (Test-Path -LiteralPath ($Letter + ':\\Windows\\System32'))

$volSerial = [string](Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='${{Letter}}:'" -ErrorAction SilentlyContinue).VolumeSerialNumber
$onAc = $null
try {{
    Add-Type -AssemblyName System.Windows.Forms
    $lineStatus = [string][System.Windows.Forms.SystemInformation]::PowerStatus.PowerLineStatus
    if ($lineStatus -eq 'Online') {{ $onAc = $true }} elseif ($lineStatus -eq 'Offline') {{ $onAc = $false }}
}} catch {{ $onAc = $null }}

$procList = New-Object System.Collections.Generic.List[object]
foreach ($p in @(Get-Process -ErrorAction SilentlyContinue)) {{
    $pName = [string]$p.ProcessName
    $pPath = ''
    try {{ $pPath = [string]$p.Path }} catch {{ $pPath = '' }}
    if ($pName) {{
        $procList.Add(@{{ name = $pName; path = $pPath }})
    }}
}}
foreach ($wp in @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue)) {{
    $wName = [string]$wp.Name
    $wPath = [string]$wp.ExecutablePath
    if ($wPath -and $wPath.ToUpperInvariant().StartsWith(($Letter + ':\\'))) {{
        $procList.Add(@{{ name = $wName; path = $wPath }})
    }}
}}

@{{
    is_admin = [bool]$isAdmin
    on_ac = $onAc
    system_drive = $sysDrive
    user_profile = [string]$env:USERPROFILE
    volumes = $volsOut
    target = @{{
        exists = [bool]($null -ne $targetVol)
        drive_type = if ($targetVol) {{ [string]$targetVol.DriveType }} else {{ '' }}
        volume_serial = $volSerial
        fs = if ($targetVol) {{ [string]$targetVol.FileSystem }} else {{ '' }}
        label = if ($targetVol) {{ [string]$targetVol.FileSystemLabel }} else {{ '' }}
        free_bytes = if ($targetVol) {{ [int64]$targetVol.SizeRemaining }} else {{ 0 }}
        total_bytes = if ($targetVol) {{ [int64]$targetVol.Size }} else {{ 0 }}
        disk_number = if ($part -and $null -ne $part.DiskNumber) {{ [int]$part.DiskNumber }} else {{ $null }}
        partition_number = if ($part -and $null -ne $part.PartitionNumber) {{ [int]$part.PartitionNumber }} else {{ $null }}
        gpt_type = $gptType
        bus_type = if ($disk) {{ [string]$disk.BusType }} else {{ '' }}
        media_type = if ($physDisk) {{ [string]$physDisk.MediaType }} else {{ '' }}
        is_boot = [bool](($part -and $part.IsBoot) -or ($disk -and $disk.IsBoot))
        is_system = [bool](($part -and $part.IsSystem) -or ($disk -and $disk.IsSystem))
        is_offline = [bool]($part -and $part.IsOffline)
        is_readonly = [bool](($part -and $part.IsReadOnly) -or ($disk -and $disk.IsReadOnly))
        is_efi = [bool]$isEfi
        has_pagefile = [bool]$hasPagefile
        is_os_volume = [bool]$isOsVol
        has_xbox_dirs = [bool]$hasXboxDirs
    }}
    processes = $procList
}} | ConvertTo-Json -Depth 6 -Compress
"""


def _build_format_volume_ps(letter: str, label: str, identity: dict[str, Any]) -> str:
    serial = re.sub(r"[^0-9A-Fa-f]", "", str(identity["volume_serial"]))
    disk_number = int(identity["disk_number"])
    partition_number = int(identity["partition_number"])
    total_bytes = int(identity["total_bytes"])
    safe_lbl = _sanitize_volume_label(label)
    lbl_arg = f" -NewFileSystemLabel '{safe_lbl}'" if safe_lbl else ""
    sid = AUTHENTICATED_USERS_SID
    return f"""
$ProgressPreference = 'SilentlyContinue'
$ErrorActionPreference = 'Stop'
$Letter = '{letter}'
$nowSerial = [string](Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='${{Letter}}:'").VolumeSerialNumber
$nowPart = Get-Partition -DriveLetter '{letter}' | Select-Object -First 1
$nowVol = Get-Volume -DriveLetter '{letter}' | Select-Object -First 1
if ($nowSerial -ne '{serial}' -or [int]$nowPart.DiskNumber -ne {disk_number} -or
    [int]$nowPart.PartitionNumber -ne {partition_number} -or [int64]$nowVol.Size -ne {total_bytes}) {{
    throw "Drive ${{Letter}}: is no longer the card that was backed up; nothing was formatted."
}}
$formatted = Format-Volume -DriveLetter '{letter}' -FileSystem NTFS{lbl_arg} -Confirm:$false -Force
& icacls.exe ($Letter + ':\\') /grant '{sid}:(OI)(CI)M' | Out-Null
if ($LASTEXITCODE -ne 0) {{ throw "Failed granting Authenticated Users Modify ACL on ${{Letter}}:\\ (icacls exit code $LASTEXITCODE)" }}
$verifyVol = Get-Volume -DriveLetter '{letter}' -ErrorAction Stop | Select-Object -First 1
@{{
    ok = ($verifyVol.FileSystem -eq 'NTFS')
    drive_letter = '{letter}'
    fs = [string]$verifyVol.FileSystem
    label = [string]$verifyVol.FileSystemLabel
    free_bytes = [int64]$verifyVol.SizeRemaining
    total_bytes = [int64]$verifyVol.Size
}} | ConvertTo-Json -Compress
"""


def _build_write_volume_cache_ps(letter: str) -> str:
    safe_letter = assert_safe_drive_letter(letter)
    return (
        "$ProgressPreference = 'SilentlyContinue'\n"
        "$ErrorActionPreference = 'Stop'\n"
        f"Write-VolumeCache -DriveLetter '{safe_letter}' | Out-Null\n"
    )


def _flush_volume_cache(
    transport: HandheldTransport,
    letter: str,
    *,
    timeout: int = 600,
) -> bool:
    """Flush Windows write buffers for a drive letter and report whether Windows confirmed it."""
    safe_letter = assert_safe_drive_letter(letter)
    return transport.run_powershell(_build_write_volume_cache_ps(safe_letter), timeout=max(15, int(timeout))).ok


def _volume_identity(target: dict[str, Any], letter: str) -> dict[str, Any]:
    """Return the fields that must stay constant between backup and format, refusing if any is unknown."""
    identity = {
        "volume_serial": str(target.get("volume_serial") or "").strip().upper(),
        "disk_number": target.get("disk_number"),
        "partition_number": target.get("partition_number"),
        "total_bytes": int(target.get("total_bytes") or 0),
    }
    missing = [label for key, label in _IDENTITY_LABELS.items() if identity[key] in (None, "")]
    if identity["total_bytes"] <= 0:
        missing.append(_IDENTITY_LABELS["total_bytes"])
    if missing:
        raise SafetyViolationError(
            f"Drive {letter}: could not be identified reliably ({', '.join(sorted(set(missing)))} unavailable), "
            "so it will not be formatted."
        )
    return identity


def _assert_removable_card(target: dict[str, Any], volumes: list[Any], letter: str) -> None:
    """Refuse hard drives and SSDs that share a bus type with card readers."""
    bus = str(target.get("bus_type") or "").strip().lower()
    if bus not in _BUS_TYPES_REQUIRING_REMOVABLE_MEDIA:
        return
    drive_type = str(target.get("drive_type") or "").strip()
    if not drive_type:
        listed = next(
            (v for v in volumes if isinstance(v, dict) and str(v.get("letter") or "").strip().upper() == letter),
            {},
        )
        drive_type = str(listed.get("drive_type") or "").strip()
    if drive_type.lower() not in ("removable", "2"):
        raise SafetyViolationError(
            f"Drive {letter}: is a {drive_type or 'unidentified'} disk, not a removable card, "
            "and cannot be formatted by the microSD NTFS migrator."
        )


def _run_preflight(transport: HandheldTransport, letter: str, *, timeout: int) -> dict[str, Any]:
    res = transport.run_powershell(_build_sd_preflight_ps(letter), timeout=timeout)
    clean_stdout = _strip_clixml(res.stdout or "").strip()
    if not res.ok or not clean_stdout:
        raise SafetyViolationError(
            (_strip_clixml(res.stderr or "") or f"Could not inspect drive {letter}: safety metadata.").strip()
        )
    try:
        parsed = json.loads(clean_stdout)
    except json.JSONDecodeError as exc:
        raise SafetyViolationError(f"Drive pre-flight check returned invalid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise SafetyViolationError("Drive pre-flight check returned an unexpected result.")
    return parsed


def _process_list(preflight: dict[str, Any]) -> list[dict[str, Any]]:
    """Return the running-process list; Windows always has some, so an empty one means the query failed."""
    procs = preflight.get("processes")
    if not isinstance(procs, list) or not procs:
        raise SafetyViolationError("Could not list running programs on the handheld, so formatting is blocked.")
    return procs


def _assert_still_safe_to_format(
    transport: HandheldTransport,
    letter: str,
    identity: dict[str, Any],
    *,
    source_fs: str,
    has_xbox_dirs: bool,
    target_root_override: str,
    timeout: int,
) -> None:
    """Repeat the checks that can go stale during a backup that may have taken hours."""
    now = _run_preflight(transport, letter, timeout=timeout)
    target = now.get("target") if isinstance(now.get("target"), dict) else {}
    if not target.get("exists") or _volume_identity(target, letter) != identity:
        raise SafetyViolationError(
            f"Drive {letter}: is no longer the card that was backed up. Nothing was formatted."
        )
    if now.get("on_ac") is not True:
        raise SafetyViolationError("The charger was disconnected during the backup. Nothing was formatted.")
    blocking = _detect_blocking_processes(
        _process_list(now),
        letter,
        target_root_override=target_root_override,
        source_fs=source_fs,
        has_xbox_dirs=has_xbox_dirs,
    )
    if blocking:
        raise SafetyViolationError(
            f"These programs started during the backup and may be using {letter}: ({', '.join(blocking)}). "
            "Nothing was formatted. Close them and start again."
        )


def _assert_volume_unchanged_since_backup(
    transport: HandheldTransport,
    *,
    target_root: str,
    staging_path: str,
    timeout: int,
) -> None:
    """Compare every file's size and modified time with the manifest, immediately before formatting."""
    py = "import json, os, sys\n" + _REMOTE_WIN_LONG_PATH_PREAMBLE + _KEEP_AWAKE_SNIPPET + (
        """
target_root = %s
staging_path = %s
excluded = {"$recycle.bin", "system volume information"}
try:
    with open(lp(os.path.join(unlp(staging_path), "manifest.json")), "r", encoding="utf-8") as mfh:
        expected = {e["rel_path"]: (int(e["bytes"]), int(e["mtime_ns"])) for e in json.load(mfh)["entries"]}
    root = unlp(os.path.abspath(unlp(target_root)))
    def fail(exc):
        raise exc
    changed = ""
    seen = 0
    for cur, subdirs, files in os.walk(lp(root), topdown=True, followlinks=False, onerror=fail):
        rel_dir = os.path.relpath(unlp(cur), root).replace("\\\\", "/")
        top = rel_dir == "."
        subdirs[:] = [
            d for d in subdirs
            if not (top and d.lower() in excluded) and not os.path.islink(lp(os.path.join(cur, d)))
        ]
        for fn in files:
            if top and fn.lower() in excluded:
                continue
            fp = lp(os.path.join(cur, fn))
            if os.path.islink(fp):
                continue
            rel = fn if top else rel_dir + "/" + fn
            st = os.stat(fp)
            seen += 1
            if expected.get(rel) != (int(st.st_size), int(st.st_mtime_ns)):
                changed = changed or rel
    if not changed and seen != len(expected):
        changed = "a file was removed"
    print(json.dumps({"ok": not changed, "error": changed}))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
""" % (json.dumps(target_root), json.dumps(staging_path))  # noqa: UP031
    )
    res = transport.run_python(py, timeout=timeout)
    try:
        parse_remote_json_result(res, "the check did not finish", require_ok=True)
    except SafetyViolationError as exc:
        raise SafetyViolationError(
            f"The card changed after it was backed up ({exc}). Nothing was formatted. "
            f"The backup is at {staging_path}; start again to include the latest files."
        ) from exc


def _has_local_override_xbox_dirs(target_root: str) -> bool:
    cleaned = (target_root or "").strip()
    if not cleaned or cleaned.startswith(("\\\\", "//")) or re.fullmatch(r"[A-Za-z]:\\?", cleaned):
        return False
    p = Path(cleaned)
    if not p.is_dir():
        return False
    try:
        return any(child.name.lower() in XBOX_VOLUME_TOP_DIRS for child in p.iterdir())
    except OSError:
        return False


def _detect_blocking_processes(
    processes: list[dict[str, Any]],
    target_letter: str,
    target_root_override: str = "",
    *,
    source_fs: str = "exFAT",
    has_xbox_dirs: bool = False,
) -> list[str]:
    """Identify running launchers, emulators, or card-resident processes that block safe formatting.

    Windows 11 Xbox Full Screen Experience runs ``XboxPcApp.exe`` continuously as the session shell,
    and Windows Store never installs ``XboxGames`` on ``exFAT`` or ``FAT32`` media. ``XboxPcApp``
    and ``XboxApp`` are only blocked when the source filesystem is ``NTFS``, when ``XboxGames`` or
    ``WindowsApps`` exists on the target volume, or when the process executable resides on the card.
    """
    win_prefix = f"{target_letter.lower()}:\\"
    posix_prefix = ""
    win_override_root = ""
    win_override_prefix = ""
    if target_root_override:
        if target_root_override.startswith("/") and not target_root_override.startswith("//"):
            posix_prefix = target_root_override.rstrip("/") + "/"
        else:
            win_override_root = target_root_override.replace("/", "\\").rstrip("\\").lower()
            if win_override_root:
                win_override_prefix = win_override_root + "\\"

    block_xbox_shell = (source_fs or "").strip().upper() == "NTFS" or bool(has_xbox_dirs)

    found: set[str] = set()
    for item in processes:
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get("name") or "").strip()
        raw_path = str(item.get("path") or "").strip()
        stem = raw_name.lower().removesuffix(".exe").strip()

        if raw_path:
            norm_win = raw_path.replace("/", "\\").lower()
            if norm_win.startswith(win_prefix) or (
                win_override_root
                and (norm_win == win_override_root or norm_win.startswith(win_override_prefix))
            ):
                leaf = raw_name or norm_win.rsplit("\\", 1)[-1]
                found.add(f"{leaf} ({raw_path})")
                continue
            if posix_prefix and (
                raw_path == target_root_override.rstrip("/") or raw_path.startswith(posix_prefix)
            ):
                leaf = raw_name or Path(raw_path).name
                found.add(f"{leaf} ({raw_path})")
                continue

        if stem in BLOCKED_SD_FORMAT_PROCESSES or (
            block_xbox_shell and stem in CONDITIONAL_XBOX_SHELL_PROCESSES
        ):
            disp = raw_name if raw_name.lower().endswith(".exe") else f"{raw_name}.exe"
            found.add(disp)
            continue

    return sorted(found)


def _choose_staging_volume(
    volumes: list[dict[str, Any]],
    *,
    target_letter: str,
    system_drive: str,
    staging_drive_letter: str,
    used_files: int,
    used_bytes: int,
    empty_dirs: int = 0,
    safety_buffer_bytes: int,
    os_reserve_bytes: int,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Select and validate the staging drive, enforcing buffer and C: OS reserve floors."""
    needs_backup = bool(used_files > 0 or used_bytes > 0 or empty_dirs > 0)
    other_vols = [
        v
        for v in volumes
        if isinstance(v, dict)
        and str(v.get("letter") or "").strip().upper() not in ("", target_letter)
    ]
    c_vol = next(
        (v for v in volumes if isinstance(v, dict) and str(v.get("letter") or "").strip().upper() == system_drive),
        None,
    )
    c_free = max(0, int(c_vol.get("free_bytes") or 0)) if c_vol is not None else 0

    if staging_drive_letter.strip():
        req_letter = assert_safe_drive_letter(staging_drive_letter)
        if req_letter == target_letter:
            raise SafetyViolationError(
                f"Staging drive ({req_letter}:) cannot be the same drive being formatted ({target_letter}:)."
            )
        chosen = next(
            (v for v in other_vols if str(v.get("letter") or "").strip().upper() == req_letter),
            None,
        )
        if chosen is None:
            raise SafetyViolationError(f"Requested staging drive {req_letter}: was not found.")
    else:
        if not other_vols:
            if needs_backup:
                raise SafetyViolationError(
                    f"There is no other drive to back up {target_letter}: to, so it will not be erased."
                )
            return {"letter": system_drive, "free_bytes": 0, "total_bytes": 0}, {
                "requires_backup": False,
                "used_bytes": 0,
                "safety_buffer_bytes": safety_buffer_bytes,
                "os_reserve_bytes": os_reserve_bytes,
                "staging_free_bytes": 0,
                "c_free_bytes": c_free,
                "c_free_after_staging_bytes": c_free,
            }

        def _score(vol: dict[str, Any]) -> tuple[int, int, int]:
            v_let = str(vol.get("letter") or "").strip().upper()
            v_free = max(0, int(vol.get("free_bytes") or 0))
            floor = max(safety_buffer_bytes, os_reserve_bytes) if v_let == system_drive else safety_buffer_bytes
            usable = v_free - floor
            return (usable, v_free, 1 if v_let == system_drive else 0)

        chosen = max(other_vols, key=_score)

    stg_letter = str(chosen.get("letter") or "").strip().upper()
    stg_free = max(0, int(chosen.get("free_bytes") or 0))
    required_on_staging = used_bytes + safety_buffer_bytes
    c_after_staging = (c_free - used_bytes) if stg_letter == system_drive else c_free

    space_summary = {
        "requires_backup": needs_backup,
        "staging_drive": stg_letter,
        "used_bytes": used_bytes,
        "safety_buffer_bytes": safety_buffer_bytes,
        "required_staging_bytes": required_on_staging,
        "staging_free_bytes": stg_free,
        "os_reserve_bytes": os_reserve_bytes,
        "c_free_bytes": c_free,
        "c_free_after_staging_bytes": c_after_staging,
    }

    if needs_backup:
        if stg_free < required_on_staging:
            need_gib = required_on_staging / (1024**3)
            avail_gib = stg_free / (1024**3)
            buf_gib = safety_buffer_bytes / (1024**3)
            raise SafetyViolationError(
                f"There is not enough free space on {stg_letter}: to back up the card first. It needs {need_gib:.1f} GiB free "
                f"({buf_gib:.0f} GiB of that is kept spare) and has {avail_gib:.1f} GiB. Free up some space, or connect another drive."
            )
        if stg_letter == system_drive and c_vol is not None and c_after_staging < os_reserve_bytes:
            res_gib = os_reserve_bytes / (1024**3)
            rem_gib = max(0, c_after_staging) / (1024**3)
            raise SafetyViolationError(
                f"Backing up the card would leave only {rem_gib:.1f} GiB free on {system_drive}:, and Windows needs at least "
                f"{res_gib:.0f} GiB. Free up some space, or connect another drive."
            )

    return chosen, space_summary


def _resolve_staging_directory(
    staging_letter: str,
    target_letter: str,
    *,
    system_drive: str,
    user_profile: str,
    stamp: str,
    drive_root_overrides: dict[str, str] | None,
) -> str:
    overrides = {k.upper(): v for k, v in (drive_root_overrides or {}).items() if v}
    folder_leaf = f"{target_letter}_to_ntfs_{stamp}"
    if staging_letter in overrides:
        base = _validate_path_allow_posix(overrides[staging_letter])
        if base.startswith("/"):
            return f"{base.rstrip('/')}/AllyCompanion/sd_staging/{folder_leaf}"
        trimmed = base.rstrip("\\/")
        return assert_safe_windows_target(f"{trimmed}\\AllyCompanion\\sd_staging\\{folder_leaf}")

    if staging_letter == system_drive and user_profile.strip():
        up = user_profile.strip().rstrip("\\/")
        if up.startswith("/"):
            return f"{up}/AllyCompanion/sd_staging/{folder_leaf}"
        return assert_safe_windows_target(f"{up}\\AllyCompanion\\sd_staging\\{folder_leaf}")

    return assert_safe_windows_target(f"{staging_letter}:\\AllyCompanion\\sd_staging\\{folder_leaf}")


def _resolve_target_root_path(
    target_letter: str,
    drive_root_overrides: dict[str, str] | None,
) -> str:
    overrides = {k.upper(): v for k, v in (drive_root_overrides or {}).items() if v}
    if target_letter in overrides:
        return _validate_path_allow_posix(overrides[target_letter])
    return f"{target_letter}:\\"


def _scan_volume_usage(
    transport: HandheldTransport,
    target_root: str,
    *,
    timeout: int = 120,
) -> dict[str, Any]:
    py = "import json, os, posixpath, sys\n" + _REMOTE_WIN_LONG_PATH_PREAMBLE + (
        """
target_root = %s
excluded = {"$recycle.bin", "system volume information"}
xbox_top_dirs = {"xboxgames", "windowsapps"}
reserved = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
forbidden_chars = set('<>:"|?*')

def validate_ntfs_rel_segments(rel_raw):
    norm = (rel_raw or "").replace("\\\\", "/")
    if not norm or not norm.strip() or norm.startswith("/") or norm.endswith("/") or "//" in norm or "\\x00" in norm:
        raise ValueError(f"NTFS-incompatible relative path on volume: {rel_raw!r}")
    segs = norm.split("/")
    for seg in segs:
        if not seg or seg in (".", "..") or seg.endswith(".") or seg.endswith(" "):
            raise ValueError(f"NTFS does not allow a name that ends in a dot or space. Rename this on the card first: {rel_raw}")
        if any((ch in forbidden_chars or ord(ch) < 32) for ch in seg):
            raise ValueError(f"NTFS does not allow a character in this name. Rename it on the card first: {rel_raw}")
        if seg.split(".", 1)[0].strip().upper() in reserved:
            raise ValueError(f"Windows does not allow this file name on an NTFS card. Rename it first: {rel_raw}")
    pnorm = posixpath.normpath(norm)
    if pnorm in ("", ".", "..") or pnorm.startswith("../"):
        raise ValueError(f"Path traversal blocked on volume: {rel_raw!r}")
    return segs

root_clean = unlp(os.path.abspath(unlp(target_root)))
root_lp = lp(root_clean)
if not os.path.isdir(root_lp):
    print(json.dumps({"ok": False, "error": f"Volume root is not accessible: {target_root}"}))
    sys.exit(0)

used_files = 0
used_bytes = 0
empty_dirs = 0
has_xbox_dirs = False
walk_errors = []

try:
    for cur_dir, subdirs, filenames in os.walk(root_lp, topdown=True, followlinks=False, onerror=walk_errors.append):
        if walk_errors:
            raise walk_errors[0]
        cur_clean = unlp(cur_dir)
        is_top = os.path.normcase(cur_clean.rstrip("\\\\/")) == os.path.normcase(root_clean.rstrip("\\\\/"))
        if is_top:
            if any(d.lower() in xbox_top_dirs for d in subdirs):
                has_xbox_dirs = True
            subdirs[:] = [
                d for d in subdirs
                if d.lower() not in excluded and not os.path.islink(lp(os.path.join(cur_dir, d)))
            ]
        else:
            subdirs[:] = [d for d in subdirs if not os.path.islink(lp(os.path.join(cur_dir, d)))]

        rel_parent = os.path.relpath(cur_clean, root_clean).replace("\\\\", "/")
        for sd_name in subdirs:
            validate_ntfs_rel_segments(sd_name if rel_parent in ("", ".") else f"{rel_parent}/{sd_name}")

        reg_files = 0
        for fn in filenames:
            if is_top and fn.lower() in excluded:
                continue
            fp = os.path.join(cur_dir, fn)
            fp_lp = lp(fp)
            if os.path.islink(fp_lp):
                continue
            rel = fn if rel_parent in ("", ".") else f"{rel_parent}/{fn}"
            validate_ntfs_rel_segments(rel)
            try:
                st = os.stat(fp_lp, follow_symlinks=False)
            except OSError as exc:
                raise OSError(f"Could not stat {unlp(fp)}: {exc}") from exc
            used_files += 1
            reg_files += 1
            used_bytes += int(st.st_size)

        if not is_top and not subdirs and reg_files == 0:
            rel_dir = os.path.relpath(cur_clean, root_clean).replace("\\\\", "/")
            validate_ntfs_rel_segments(rel_dir)
            empty_dirs += 1

    if walk_errors:
        raise walk_errors[0]
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
    sys.exit(0)

print(json.dumps({
    "ok": True,
    "used_files": used_files,
    "used_bytes": used_bytes,
    "empty_dirs": empty_dirs,
    "has_xbox_dirs": has_xbox_dirs,
}))
""" % json.dumps(target_root)  # noqa: UP031
    )

    res = transport.run_python(py, timeout=timeout)
    parsed = parse_remote_json_result(res, f"Failed scanning files on {target_root}.", require_ok=True)
    return {
        "used_files": max(0, int(parsed.get("used_files") or 0)),
        "used_bytes": max(0, int(parsed.get("used_bytes") or 0)),
        "empty_dirs": max(0, int(parsed.get("empty_dirs") or 0)),
        "has_xbox_dirs": bool(parsed.get("has_xbox_dirs", False)),
    }


def _run_stage1_backup_copy(
    transport: HandheldTransport,
    *,
    target_root: str,
    staging_path: str,
    drive_letter: str,
    source_fs: str,
    timeout: int,
    copy_chunk_bytes: int = DEFAULT_SD_COPY_CHUNK_BYTES,
    watch: _Watch | None = None,
) -> dict[str, Any]:
    eff_chunk = max(65536, int(copy_chunk_bytes))
    py = (
        "import datetime, hashlib, json, os, shutil, subprocess, sys\n"
        + _REMOTE_WIN_LONG_PATH_PREAMBLE
        + _KEEP_AWAKE_SNIPPET
        + _progress_snippet(staging_path, watch)
        + (
            """
target_root = %s
staging_path = %s
if os.name == "nt" and str(staging_path).strip().startswith("/"):
    raise ValueError(f"Drive-less forward-slash staging path blocked on Windows: {staging_path}")
drive_letter = %s
source_fs = %s
chunk_sz = %d
excluded = {"$recycle.bin", "system volume information"}

def sha256_disk(path_lp):
    h = hashlib.sha256()
    with open(path_lp, "rb") as fh:
        while True:
            buf = fh.read(chunk_sz)
            if not buf:
                break
            h.update(buf)
            tick(len(buf))
    return h.hexdigest()

root_clean = unlp(os.path.abspath(unlp(target_root)))
root_lp = lp(root_clean)
staging_clean = unlp(staging_path)
files_dir = os.path.join(staging_clean, "files")
os.makedirs(lp(files_dir), exist_ok=True)

staged_records = []
empty_dirs = []
copied_bytes = 0
walk_errors = []

try:
    for cur_dir, subdirs, filenames in os.walk(root_lp, topdown=True, followlinks=False, onerror=walk_errors.append):
        if walk_errors:
            raise walk_errors[0]
        cur_clean = unlp(cur_dir)
        is_top = os.path.normcase(cur_clean.rstrip("\\\\/")) == os.path.normcase(root_clean.rstrip("\\\\/"))
        if is_top:
            subdirs[:] = [
                d for d in sorted(subdirs)
                if d.lower() not in excluded and not os.path.islink(lp(os.path.join(cur_dir, d)))
            ]
        else:
            subdirs[:] = [d for d in sorted(subdirs) if not os.path.islink(lp(os.path.join(cur_dir, d)))]

        reg_count = 0
        for fn in sorted(filenames):
            if is_top and fn.lower() in excluded:
                continue
            src_fp = os.path.join(cur_dir, fn)
            src_lp = lp(src_fp)
            if os.path.islink(src_lp):
                continue
            rel = os.path.relpath(unlp(src_fp), root_clean).replace("\\\\", "/")
            dst_fp = os.path.join(files_dir, *rel.split("/"))
            dst_lp = lp(dst_fp)
            os.makedirs(lp(os.path.dirname(dst_fp)), exist_ok=True)
            src_h = hashlib.sha256()
            src_mtime_ns = int(os.stat(src_lp).st_mtime_ns)
            written = 0
            with open(src_lp, "rb") as rfh, open(dst_lp, "wb") as wfh:
                while True:
                    buf = rfh.read(chunk_sz)
                    if not buf:
                        break
                    src_h.update(buf)
                    wfh.write(buf)
                    written += len(buf)
                    tick(len(buf))
            shutil.copystat(src_lp, dst_lp, follow_symlinks=False)
            staged_records.append((rel, dst_lp, written, src_h.hexdigest().lower(), src_mtime_ns))
            copied_bytes += written
            reg_count += 1

        if not is_top and not subdirs and reg_count == 0:
            rel_dir = os.path.relpath(cur_clean, root_clean).replace("\\\\", "/")
            empty_dirs.append(rel_dir)
            os.makedirs(lp(os.path.join(files_dir, *rel_dir.split("/"))), exist_ok=True)

    if walk_errors:
        raise walk_errors[0]

    if os.name == "nt" and len(staging_clean) >= 2 and staging_clean[1] == ":" and staging_clean[0].isalpha():
        stg_let = staging_clean[0].upper()
        try:
            subprocess.run(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-NonInteractive",
                    "-Command",
                    f"$ProgressPreference='SilentlyContinue'; Write-VolumeCache -DriveLetter '{stg_let}' -ErrorAction SilentlyContinue | Out-Null",
                ],
                capture_output=True,
                timeout=60,
                check=False,
            )
        except Exception:
            pass

    entries = []
    for rel, dst_lp, expected_sz, src_sha, src_mtime_ns in staged_records:
        dst_sha = sha256_disk(dst_lp).lower()
        sz = int(os.path.getsize(dst_lp))
        if sz != expected_sz or src_sha != dst_sha:
            raise RuntimeError(f"{rel} was not copied correctly")
        entries.append({
            "rel_path": rel,
            "bytes": sz,
            "sha256": dst_sha,
            "mtime_ns": src_mtime_ns,
        })

    manifest = {
        "action": "sd_ntfs_migration",
        "drive_letter": drive_letter,
        "source_fs": source_fs,
        "target_root": target_root,
        "staging_path": staging_clean,
        "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "source_files": len(entries),
        "source_bytes": copied_bytes,
        "empty_dirs": empty_dirs,
        "entries": entries,
    }
    manifest_path = os.path.join(staging_clean, "manifest.json")
    manifest_tmp = manifest_path + ".tmp"
    with open(lp(manifest_tmp), "w", encoding="utf-8", newline="\\n") as mfh:
        mfh.write(json.dumps(manifest, indent=2) + "\\n")
        mfh.flush()
        os.fsync(mfh.fileno())
    os.replace(lp(manifest_tmp), lp(manifest_path))
    print(json.dumps({
        "ok": True,
        "manifest_path": manifest_path,
        "files_dir": files_dir,
        "staged_files": len(entries),
        "staged_bytes": copied_bytes,
    }))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
""" % (  # noqa: UP031
                json.dumps(target_root),
                json.dumps(staging_path),
                json.dumps(drive_letter),
                json.dumps(source_fs),
                eff_chunk,
            )
        )
    )
    res = _run_watched(transport, py, timeout=timeout, staging_path=staging_path, watch=watch)
    try:
        return parse_remote_json_result(res, "the copy did not finish", require_ok=True)
    except SafetyViolationError as exc:
        raise SafetyViolationError(f"The card could not be backed up ({exc}). Nothing was erased.") from exc


def _verify_remote_tree_parity(
    transport: HandheldTransport,
    *,
    volume_root: str,
    staging_path: str,
    expected_files: int,
    expected_bytes: int,
    phase_label: str,
    timeout: int = 180,
    copy_chunk_bytes: int = DEFAULT_SD_COPY_CHUNK_BYTES,
    pre_format_full_sha_max_bytes: int = DEFAULT_PRE_FORMAT_FULL_SHA_MAX_BYTES,
    watch: _Watch | None = None,
) -> ParityReport:
    eff_chunk = max(65536, int(copy_chunk_bytes))
    eff_sha_threshold = max(0, int(pre_format_full_sha_max_bytes))
    if phase_label == "Pre-format":
        intro, outro = "The backup does not match the card", f"Nothing was erased. The backup is at {staging_path}."
    else:
        intro, outro = "The files on the card do not match the backup", f"The backup is still at {staging_path}. {_RESUME_HINT}"
    py = "import hashlib, json, os, sys\n" + _REMOTE_WIN_LONG_PATH_PREAMBLE + _KEEP_AWAKE_SNIPPET + _progress_snippet(
        staging_path, watch
    ) + (
        """
volume_root = %s
staging_path = %s
if os.name == "nt" and str(staging_path).strip().startswith("/"):
    raise ValueError(f"Drive-less forward-slash staging path blocked on Windows: {staging_path}")
phase_label = %s
chunk_sz = %d
small_vol_sha_threshold = %d
excluded = {"$recycle.bin", "system volume information"}


def sha256_disk(path_lp):
    h = hashlib.sha256()
    with open(path_lp, "rb") as fh:
        while True:
            buf = fh.read(chunk_sz)
            if not buf:
                break
            h.update(buf)
            tick(len(buf))
    return h.hexdigest()

def scan_filtered(root_dir, filter_top=False):
    clean_r = unlp(os.path.abspath(unlp(root_dir)))
    lp_r = lp(clean_r)
    if not os.path.isdir(lp_r):
        return -1, -1, set()
    count = 0
    total = 0
    rel_dirs = set()
    walk_errors = []
    for cur, subdirs, files in os.walk(lp_r, topdown=True, followlinks=False, onerror=walk_errors.append):
        if walk_errors:
            raise walk_errors[0]
        cur_clean = unlp(cur)
        is_top = os.path.normcase(cur_clean.rstrip("\\\\/")) == os.path.normcase(clean_r.rstrip("\\\\/"))
        if not is_top:
            rel_d = os.path.relpath(cur_clean, clean_r).replace("\\\\", "/")
            rel_dirs.add(os.path.normcase(rel_d) if os.name == "nt" else rel_d)
        if filter_top and is_top:
            subdirs[:] = [
                d for d in subdirs
                if d.lower() not in excluded and not os.path.islink(lp(os.path.join(cur, d)))
            ]
        else:
            subdirs[:] = [d for d in subdirs if not os.path.islink(lp(os.path.join(cur, d)))]
        for fn in files:
            if filter_top and is_top and fn.lower() in excluded:
                continue
            fp_lp = lp(os.path.join(cur, fn))
            if os.path.islink(fp_lp):
                continue
            count += 1
            total += int(os.path.getsize(fp_lp))
    if walk_errors:
        raise walk_errors[0]
    return count, total, rel_dirs

staging_clean = unlp(staging_path)
vol_clean = unlp(os.path.abspath(unlp(volume_root)))
manifest_path = os.path.join(staging_clean, "manifest.json")
files_dir = os.path.join(staging_clean, "files")
if not os.path.isfile(lp(manifest_path)) or not os.path.isdir(lp(files_dir)):
    print(json.dumps({"ok": False, "error": "Staging manifest or files folder is missing."}))
    sys.exit(0)

with open(lp(manifest_path), "r", encoding="utf-8") as mfh:
    manifest = json.loads(mfh.read())

entries = manifest.get("entries")
if not isinstance(entries, list):
    print(json.dumps({"ok": False, "error": "Staging manifest entries list is invalid."}))
    sys.exit(0)

try:
    vol_files, vol_bytes, vol_dirs = scan_filtered(vol_clean, filter_top=True)
    stg_files, stg_bytes, stg_dirs = scan_filtered(files_dir, filter_top=False)
except Exception as exc:
    print(json.dumps({"ok": False, "vol_files": -1, "vol_bytes": -1, "stg_files": -1, "stg_bytes": -1, "error": str(exc)}))
    sys.exit(0)

if vol_dirs != stg_dirs:
    print(json.dumps({
        "ok": False,
        "vol_files": vol_files,
        "vol_bytes": vol_bytes,
        "stg_files": stg_files,
        "stg_bytes": stg_bytes,
        "error": "The folders are not the same.",
    }))
    sys.exit(0)

is_pre_format = (phase_label == "Pre-format")
# Always hash the card: a same-size save rewritten during the backup is invisible to a size check.
verify_vol_sha = True
verify_stg_sha = is_pre_format or (stg_bytes < small_vol_sha_threshold)

for ent in entries:
    rel = str(ent.get("rel_path") or "")
    exp_sz = int(ent.get("bytes") or 0)
    exp_sha = str(ent.get("sha256") or "").lower()
    stg_lp = lp(os.path.join(files_dir, *rel.split("/")))
    vol_lp = lp(os.path.join(vol_clean, *rel.split("/")))
    if not os.path.isfile(stg_lp) or int(os.path.getsize(stg_lp)) != exp_sz:
        print(json.dumps({
            "ok": False,
            "vol_files": vol_files,
            "vol_bytes": vol_bytes,
            "stg_files": stg_files,
            "stg_bytes": stg_bytes,
            "error": f"The backup copy of {rel} is missing or has another size.",
        }))
        sys.exit(0)
    if not os.path.isfile(vol_lp) or int(os.path.getsize(vol_lp)) != exp_sz:
        print(json.dumps({
            "ok": False,
            "vol_files": vol_files,
            "vol_bytes": vol_bytes,
            "stg_files": stg_files,
            "stg_bytes": stg_bytes,
            "error": f"{rel} on the card is missing or has another size.",
        }))
        sys.exit(0)
    if verify_stg_sha and sha256_disk(stg_lp).lower() != exp_sha:
        print(json.dumps({
            "ok": False,
            "vol_files": vol_files,
            "vol_bytes": vol_bytes,
            "stg_files": stg_files,
            "stg_bytes": stg_bytes,
            "error": f"The backup copy of {rel} is different.",
        }))
        sys.exit(0)
    if verify_vol_sha and sha256_disk(vol_lp).lower() != exp_sha:
        print(json.dumps({
            "ok": False,
            "vol_files": vol_files,
            "vol_bytes": vol_bytes,
            "stg_files": stg_files,
            "stg_bytes": stg_bytes,
            "error": f"{rel} on the card is different.",
        }))
        sys.exit(0)

for rel_dir in (manifest.get("empty_dirs") or []):
    d_segs = [s for s in str(rel_dir).replace("\\\\", "/").split("/") if s]
    if not d_segs:
        continue
    stg_dp = lp(os.path.join(files_dir, *d_segs))
    vol_dp = lp(os.path.join(vol_clean, *d_segs))
    if not os.path.isdir(stg_dp) or not os.path.isdir(vol_dp):
        print(json.dumps({
            "ok": False,
            "vol_files": vol_files,
            "vol_bytes": vol_bytes,
            "stg_files": stg_files,
            "stg_bytes": stg_bytes,
            "error": f"The folder {rel_dir} is missing.",
        }))
        sys.exit(0)

print(json.dumps({
    "ok": True,
    "vol_files": vol_files,
    "vol_bytes": vol_bytes,
    "stg_files": stg_files,
    "stg_bytes": stg_bytes,
    "manifest_files": len(entries),
    "manifest_bytes": int(manifest.get("source_bytes") or 0),
}))
""" % (  # noqa: UP031
            json.dumps(volume_root),
            json.dumps(staging_path),
            json.dumps(phase_label),
            eff_chunk,
            eff_sha_threshold,
        )
    )

    res = _run_watched(transport, py, timeout=timeout, staging_path=staging_path, watch=watch)
    if not res.ok or not res.stdout.strip():
        raise SafetyViolationError(
            f"The files could not be compared ({(res.stderr or 'the check did not finish').strip()}). {outro}"
        )
    data = json.loads(res.stdout)
    vol_f = int(data.get("vol_files", -1))
    vol_b = int(data.get("vol_bytes", -1))
    stg_f = int(data.get("stg_files", -1))
    stg_b = int(data.get("stg_bytes", -1))

    if not data.get("ok"):
        raise SafetyViolationError(f"{intro} ({data.get('error') or 'they differ'}). {outro}")

    report = ParityReport(
        source_files=expected_files,
        source_bytes=expected_bytes,
        dest_files=stg_f if phase_label == "Pre-format" else vol_f,
        dest_bytes=stg_b if phase_label == "Pre-format" else vol_b,
    )
    counts_match = (
        vol_f == expected_files
        and vol_b == expected_bytes
        and stg_f == expected_files
        and stg_b == expected_bytes
        and int(data.get("manifest_files", -1)) == expected_files
        and int(data.get("manifest_bytes", -1)) == expected_bytes
    )
    if (expected_files > 0 and not report.matched) or not counts_match:
        raise SafetyViolationError(
            f"{intro} (expected {_files(expected_files)} and {expected_bytes:,} bytes, the card has {_files(vol_f)} and "
            f"{vol_b:,} bytes, the backup has {_files(stg_f)} and {stg_b:,} bytes). {outro}"
        )
    return report


_RESUME_HINT = (
    "Don't delete it. Connect the handheld again, then choose Finish Restoring Card on the Storage & Captures page."
)


def _run_stage3_restore_copy(
    transport: HandheldTransport,
    *,
    target_root: str,
    staging_path: str,
    timeout: int,
    copy_chunk_bytes: int = DEFAULT_SD_COPY_CHUNK_BYTES,
    watch: _Watch | None = None,
) -> dict[str, Any]:
    eff_chunk = max(65536, int(copy_chunk_bytes))
    py = "import hashlib, json, os, posixpath, shutil, sys\n" + _REMOTE_WIN_LONG_PATH_PREAMBLE + _KEEP_AWAKE_SNIPPET + _progress_snippet(
        staging_path, watch
    ) + (
        """
target_root = %s
staging_path = %s
if os.name == "nt" and str(staging_path).strip().startswith("/"):
    raise ValueError(f"Drive-less forward-slash staging path blocked on Windows: {staging_path}")
chunk_sz = %d
reserved = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}

def sha256_disk(path_lp):
    h = hashlib.sha256()
    with open(path_lp, "rb") as fh:
        while True:
            buf = fh.read(chunk_sz)
            if not buf:
                break
            h.update(buf)
            tick(len(buf))
    return h.hexdigest()

def safe_rel_segments(rel_raw):
    norm = (rel_raw or "").replace("\\\\", "/")
    if not norm or not norm.strip() or norm.startswith("/") or norm.endswith("/") or "//" in norm or "\\x00" in norm:
        raise ValueError(f"Unsafe relative path in staging manifest: {rel_raw!r}")
    segs = norm.split("/")
    if ":" in segs[0]:
        raise ValueError(f"Drive-prefixed path blocked in staging manifest: {rel_raw!r}")
    for seg in segs:
        if not seg or seg in (".", "..") or seg.endswith(".") or seg.endswith(" "):
            raise ValueError(f"Unsafe path segment in staging manifest: {rel_raw!r}")
        if any((ch in '<>:"|?*' or ord(ch) < 32) for ch in seg):
            raise ValueError(f"NTFS-disallowed character in staging manifest: {rel_raw!r}")
        if seg.split(".", 1)[0].strip().upper() in reserved:
            raise ValueError(f"Reserved Windows filename blocked in staging manifest: {rel_raw!r}")
    pnorm = posixpath.normpath(norm)
    if pnorm in ("", ".", "..") or pnorm.startswith("../"):
        raise ValueError(f"Path traversal blocked in staging manifest: {rel_raw!r}")
    return segs

staging_clean = unlp(staging_path)
target_clean = unlp(target_root)
manifest_path = os.path.join(staging_clean, "manifest.json")
files_dir = os.path.join(staging_clean, "files")
if not os.path.isfile(lp(manifest_path)) or not os.path.isdir(lp(files_dir)):
    print(json.dumps({"ok": False, "error": "Staging manifest or files folder missing before restore."}))
    sys.exit(0)

try:
    with open(lp(manifest_path), "r", encoding="utf-8") as mfh:
        manifest = json.loads(mfh.read())

    for rel_dir in (manifest.get("empty_dirs") or []):
        d_segs = safe_rel_segments(str(rel_dir))
        os.makedirs(lp(os.path.join(target_clean, *d_segs)), exist_ok=True)

    suffix = ".ally_sd_restore.part"
    # Leftovers of our own interrupted copy would otherwise fail the final parity check.
    for cur, _dirs, names in os.walk(lp(target_clean)):
        for name in names:
            if name.endswith(suffix):
                os.remove(lp(os.path.join(cur, name)))
    restored_files = 0
    restored_bytes = 0
    for ent in (manifest.get("entries") or []):
        rel = str(ent.get("rel_path") or "")
        segs = safe_rel_segments(rel)
        exp_sha = str(ent.get("sha256") or "").lower()
        exp_sz = int(ent.get("bytes") or 0)
        src_fp = os.path.join(files_dir, *segs)
        dst_fp = os.path.join(target_clean, *segs)
        src_lp = lp(src_fp)
        dst_lp = lp(dst_fp)
        if not os.path.isfile(src_lp) or os.path.islink(src_lp):
            raise RuntimeError(f"the backup has no copy of {rel}")
        if os.path.lexists(dst_lp):
            # Only possible when resuming: keep verified files, never replace one the user changed since.
            if os.path.isfile(dst_lp) and os.path.getsize(dst_lp) == exp_sz and sha256_disk(dst_lp).lower() == exp_sha:
                restored_files += 1
                restored_bytes += exp_sz
                continue
            raise RuntimeError(f"there is already a different file on the card: {rel}")
        dst_dir = os.path.dirname(dst_fp)
        dst_leaf = os.path.basename(dst_fp)
        os.makedirs(lp(dst_dir), exist_ok=True)
        if len(dst_leaf) + len(suffix) > 240:
            short_tag = hashlib.sha256(dst_leaf.encode("utf-8")).hexdigest()[:16]
            part_leaf = f".ally_sd_{short_tag}{suffix}"
        else:
            part_leaf = f"{dst_leaf}{suffix}"
        part_lp = lp(os.path.join(dst_dir, part_leaf))
        try:
            stream_h = hashlib.sha256()
            written = 0
            with open(src_lp, "rb") as rfh, open(part_lp, "wb") as wfh:
                while True:
                    buf = rfh.read(chunk_sz)
                    if not buf:
                        break
                    stream_h.update(buf)
                    wfh.write(buf)
                    written += len(buf)
                    tick(len(buf))
            shutil.copystat(src_lp, part_lp, follow_symlinks=False)
            act_sha = stream_h.hexdigest().lower()
            if act_sha != exp_sha or written != exp_sz:
                raise RuntimeError(f"{rel} was not copied correctly")
            os.replace(part_lp, dst_lp)
        except BaseException:
            if os.path.exists(part_lp):
                try:
                    os.remove(part_lp)
                except OSError:
                    pass
            raise
        restored_files += 1
        restored_bytes += written

    print(json.dumps({
        "ok": True,
        "restored_files": restored_files,
        "restored_bytes": restored_bytes,
    }))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
""" % (  # noqa: UP031
            json.dumps(target_root),
            json.dumps(staging_path),
            eff_chunk,
        )
    )

    res = _run_watched(transport, py, timeout=timeout, staging_path=staging_path, watch=watch)
    data = json.loads(res.stdout) if res.ok and res.stdout.strip() else {"error": (res.stderr or "").strip()}
    if not data.get("ok"):
        raise SafetyViolationError(
            f"Not all files could be put back ({data.get('error') or 'the copy did not finish'}). "
            f"The complete backup is at {staging_path}. {_RESUME_HINT}"
        )
    return data


def _remove_staging_directory(
    transport: HandheldTransport,
    staging_path: str,
    *,
    timeout: int = 120,
) -> bool:
    _validate_path_allow_posix(staging_path)
    py = "import json, os, shutil, stat, sys\n" + _REMOTE_WIN_LONG_PATH_PREAMBLE + (
        """
staging_path = %s
if os.name == "nt" and str(staging_path).strip().startswith("/"):
    raise ValueError(f"Drive-less forward-slash staging path blocked on Windows: {staging_path}")
stg_lp = lp(staging_path)

if os.path.isdir(stg_lp) and not os.path.islink(stg_lp):
    if sys.version_info >= (3, 12):
        def _clear_ro_exc(func, path, _exc):
            try:
                p_lp = lp(path)
                os.chmod(p_lp, stat.S_IWRITE)
                func(p_lp)
            except OSError:
                pass
        shutil.rmtree(stg_lp, onexc=_clear_ro_exc)
    else:
        def _clear_ro_err(func, path, _exc_info):
            try:
                p_lp = lp(path)
                os.chmod(p_lp, stat.S_IWRITE)
                func(p_lp)
            except OSError:
                pass
        shutil.rmtree(stg_lp, onerror=_clear_ro_err)

print(json.dumps({"ok": not os.path.exists(stg_lp)}))
""" % json.dumps(staging_path)  # noqa: UP031
    )
    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return False
    try:
        return bool(json.loads(res.stdout).get("ok"))
    except json.JSONDecodeError:
        return False


def preview_or_migrate_sd_to_ntfs(
    transport: HandheldTransport,
    *,
    drive_letter: str,
    dry_run: bool = True,
    confirm_token: str = "",
    staging_drive_letter: str = "",
    new_volume_label: str = "",
    keep_staging_backup: bool = False,
    safety_buffer_bytes: int = DEFAULT_SD_STAGING_BUFFER_BYTES,
    os_reserve_bytes: int = DEFAULT_OS_RESERVE_BYTES,
    progress: Any | None = None,
    timeout: int = 3600,
    probe_timeout: int = 45,
    format_timeout: int = 300,
    drive_root_overrides: dict[str, str] | None = None,
    pre_format_verify_hook: Callable[[str, str], None] | None = None,
    post_restore_verify_hook: Callable[[str, str], None] | None = None,
    allow_preview_blockers: bool = False,
    min_throughput_bytes_per_sec: int = DEFAULT_SD_MIN_THROUGHPUT_BYTES_PER_SEC,
    timeout_headroom_seconds: int = DEFAULT_SD_TIMEOUT_HEADROOM_SECONDS,
    copy_chunk_bytes: int = DEFAULT_SD_COPY_CHUNK_BYTES,
    pre_format_full_sha_max_bytes: int = DEFAULT_PRE_FORMAT_FULL_SHA_MAX_BYTES,
) -> dict[str, Any]:
    """Preview or safely migrate an exFAT microSD/secondary volume to NTFS with verified backup & restore."""
    kwargs: dict[str, Any] = {
        "drive_letter": drive_letter,
        "dry_run": dry_run,
        "confirm_token": confirm_token,
        "staging_drive_letter": staging_drive_letter,
        "new_volume_label": new_volume_label,
        "keep_staging_backup": keep_staging_backup,
        "safety_buffer_bytes": safety_buffer_bytes,
        "os_reserve_bytes": os_reserve_bytes,
        "progress": progress,
        "timeout": timeout,
        "probe_timeout": probe_timeout,
        "format_timeout": format_timeout,
        "drive_root_overrides": drive_root_overrides,
        "pre_format_verify_hook": pre_format_verify_hook,
        "post_restore_verify_hook": post_restore_verify_hook,
        "allow_preview_blockers": allow_preview_blockers,
        "min_throughput_bytes_per_sec": min_throughput_bytes_per_sec,
        "timeout_headroom_seconds": timeout_headroom_seconds,
        "copy_chunk_bytes": copy_chunk_bytes,
        "pre_format_full_sha_max_bytes": pre_format_full_sha_max_bytes,
    }
    if dry_run or (confirm_token or "").strip() != f"FORMAT-{assert_safe_drive_letter(drive_letter)}-TO-NTFS":
        return _migrate_sd_to_ntfs(transport, **kwargs)
    with device_operation(transport, "storage.migrate_sd_ntfs"):
        return _migrate_sd_to_ntfs(transport, **kwargs)


def _migrate_sd_to_ntfs(
    transport: HandheldTransport,
    *,
    drive_letter: str,
    dry_run: bool,
    confirm_token: str,
    staging_drive_letter: str,
    new_volume_label: str,
    keep_staging_backup: bool,
    safety_buffer_bytes: int,
    os_reserve_bytes: int,
    progress: Any | None,
    timeout: int,
    probe_timeout: int,
    format_timeout: int,
    drive_root_overrides: dict[str, str] | None,
    pre_format_verify_hook: Callable[[str, str], None] | None,
    post_restore_verify_hook: Callable[[str, str], None] | None,
    allow_preview_blockers: bool,
    min_throughput_bytes_per_sec: int,
    timeout_headroom_seconds: int,
    copy_chunk_bytes: int,
    pre_format_full_sha_max_bytes: int,
) -> dict[str, Any]:
    """Preview or safely migrate an exFAT microSD/secondary volume to NTFS with verified backup & restore."""
    letter = assert_safe_drive_letter(drive_letter)
    if letter == "C":
        raise SafetyViolationError("Drive C: is the Windows system drive and can never be formatted.")

    eff_buffer = max(0, int(safety_buffer_bytes))
    eff_os_reserve = max(0, int(os_reserve_bytes))

    _report_migration_progress(
        progress,
        pct=2.0,
        stage="preflight",
        message=f"Looking at {letter}:",
    )

    preflight = _run_preflight(transport, letter, timeout=probe_timeout)

    system_drive = str(preflight.get("system_drive") or "C").strip().upper() or "C"
    if letter == system_drive:
        raise SafetyViolationError(
            f"Drive {letter}: is the active Windows system drive and can never be formatted."
        )

    target = preflight.get("target") if isinstance(preflight.get("target"), dict) else {}
    if not target.get("exists"):
        raise SafetyViolationError(f"Drive {letter}: was not found on the handheld.")

    disk_num_raw = target.get("disk_number")
    if disk_num_raw is None:
        raise SafetyViolationError(
            f"Drive {letter}: physical disk number could not be verified; formatting is blocked when disk topology is unresolved."
        )
    try:
        disk_num = int(disk_num_raw)
    except (TypeError, ValueError) as exc:
        raise SafetyViolationError(
            f"Drive {letter}: reported invalid disk number {disk_num_raw!r}; formatting is blocked."
        ) from exc
    if disk_num == 0:
        raise SafetyViolationError(
            f"Drive {letter}: resides on Disk 0 (primary internal system disk) and cannot be formatted."
        )
    if disk_num < 0:
        raise SafetyViolationError(
            f"Drive {letter}: reported invalid disk number {disk_num}; formatting is blocked."
        )

    gpt_type = str(target.get("gpt_type") or "").strip().lower()
    if (
        bool(target.get("is_os_volume"))
        or bool(target.get("is_boot"))
        or bool(target.get("is_system"))
        or bool(target.get("is_efi"))
        or bool(target.get("has_pagefile"))
        or gpt_type in _PROTECTED_GPT_TYPES
    ):
        raise SafetyViolationError(
            f"Drive {letter}: is an OS, boot, EFI, recovery, or pagefile partition and cannot be formatted."
        )

    if bool(target.get("is_readonly")) or bool(target.get("is_offline")):
        raise SafetyViolationError(
            f"Drive {letter}: is locked, so nothing can be written to it. Check the small switch on the side of the card or its adapter."
        )

    bus_type_raw = str(target.get("bus_type") or "").strip()
    media_type_raw = str(target.get("media_type") or "").strip()
    if bus_type_raw.lower() not in ALLOWED_REMOVABLE_CARD_BUS_TYPES:
        raise SafetyViolationError(
            f"Drive {letter}: resides on internal bus type {bus_type_raw!r} and cannot be formatted by the microSD NTFS migrator."
        )

    _assert_removable_card(
        target,
        preflight.get("volumes") if isinstance(preflight.get("volumes"), list) else [],
        letter,
    )
    identity = _volume_identity(target, letter)

    source_fs = str(target.get("fs") or "").strip()
    if source_fs.upper() == "NTFS":
        raise SafetyViolationError(f"Drive {letter}: is already NTFS, so there is nothing to convert.")
    if source_fs.upper() not in ("EXFAT", "FAT32", "FAT"):
        raise SafetyViolationError(
            f"Drive {letter}: has unsupported source filesystem {source_fs!r}; expected exFAT or FAT32."
        )

    # Layer 2: Pre-flight Administrator check
    is_admin_ok = bool(preflight.get("is_admin"))
    preview_warnings: list[str] = []
    if not is_admin_ok:
        admin_msg = (
            f"Formatting {letter}: needs administrator rights. Use Ally Companion from a paired computer, "
            "or open it on the handheld as an administrator."
        )
        if not (dry_run and allow_preview_blockers):
            raise SafetyViolationError(admin_msg)
        preview_warnings.append(admin_msg)

    # A card migration can outlast the battery, and Windows ignores keep-awake requests while unplugged.
    is_on_ac = preflight.get("on_ac") is True
    if not is_on_ac:
        ac_msg = "Plug the handheld into its charger first. Losing power partway would leave the card empty."
        if not dry_run:
            raise SafetyViolationError(ac_msg)
        preview_warnings.append(ac_msg)

    target_root = _resolve_target_root_path(letter, drive_root_overrides)
    eff_root_override = target_root if target_root != f"{letter}:\\" else ""

    # Layer 3: Running game, launcher, emulator, or drive-resident processes
    has_xbox_dirs = bool(target.get("has_xbox_dirs")) or _has_local_override_xbox_dirs(target_root)
    raw_procs = _process_list(preflight)
    blocking_procs = _detect_blocking_processes(
        raw_procs,
        letter,
        target_root_override=eff_root_override,
        source_fs=source_fs,
        has_xbox_dirs=has_xbox_dirs,
    )
    if blocking_procs:
        proc_msg = (
            f"Close these programs on the handheld first, because they may be using {letter}: "
            f"({', '.join(blocking_procs)})."
        )
        if not (dry_run and allow_preview_blockers):
            raise SafetyViolationError(proc_msg)
        preview_warnings.append(proc_msg)

    # Layer 4: Exact file count + used byte scan and staging headroom + C: OS reserve check
    usage = _scan_volume_usage(transport, target_root, timeout=max(120, int(probe_timeout)))
    if bool(usage.get("has_xbox_dirs")) and not has_xbox_dirs:
        late_blocking = _detect_blocking_processes(
            raw_procs,
            letter,
            target_root_override=eff_root_override,
            source_fs=source_fs,
            has_xbox_dirs=True,
        )
        if late_blocking:
            late_msg = (
                f"Close these programs on the handheld first, because they may be using {letter}: "
                f"({', '.join(late_blocking)})."
            )
            if not (dry_run and allow_preview_blockers):
                raise SafetyViolationError(late_msg)
            if not blocking_procs:
                preview_warnings.append(late_msg)
            blocking_procs = late_blocking

    used_files = int(usage["used_files"])
    used_bytes = int(usage["used_bytes"])
    empty_dirs = int(usage["empty_dirs"])
    needs_backup = bool(used_files > 0 or empty_dirs > 0)
    effective_timeout = compute_effective_transfer_timeout(
        timeout,
        used_bytes,
        min_throughput_bytes_per_sec=min_throughput_bytes_per_sec,
        headroom_seconds=timeout_headroom_seconds,
    )
    parity_timeout = max(180, 2 * effective_timeout)  # Reads both the card and the backup in full.

    volumes = preflight.get("volumes") if isinstance(preflight.get("volumes"), list) else []
    staging_vol, space_check = _choose_staging_volume(
        volumes,
        target_letter=letter,
        system_drive=system_drive,
        staging_drive_letter=staging_drive_letter,
        used_files=used_files,
        used_bytes=used_bytes,
        empty_dirs=empty_dirs,
        safety_buffer_bytes=eff_buffer,
        os_reserve_bytes=eff_os_reserve,
    )
    staging_letter = str(staging_vol.get("letter") or system_drive).strip().upper()
    stamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
    staging_path = _resolve_staging_directory(
        staging_letter,
        letter,
        system_drive=system_drive,
        user_profile=str(preflight.get("user_profile") or ""),
        stamp=stamp,
        drive_root_overrides=drive_root_overrides,
    )
    effective_label = _sanitize_volume_label(new_volume_label or str(target.get("label") or ""))
    expected_token = f"FORMAT-{letter}-TO-NTFS"

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "drive_letter": letter,
            "source_fs": source_fs,
            "target_fs": "NTFS",
            "bus_type": bus_type_raw,
            "media_type": media_type_raw,
            "volume_label": effective_label,
            "used_files": used_files,
            "used_bytes": used_bytes,
            "empty_dirs": empty_dirs,
            "used_gib": round(used_bytes / (1024**3), 2),
            "requires_backup": needs_backup,
            "staging_drive": staging_letter,
            "staging_path": staging_path,
            "effective_timeout_seconds": effective_timeout,
            "required_confirm_token": expected_token,
            "space_check": space_check,
            "is_admin_available": is_admin_ok,
            "is_on_ac_power": is_on_ac,
            "blocking_processes": list(blocking_procs),
            "warnings": preview_warnings,
            "can_proceed": bool(is_admin_ok and is_on_ac and not blocking_procs and source_fs.upper() != "NTFS"),
            "safety_steps": [
                *([
                    f"Copies {_files(used_files)} from the card to {staging_path}",
                    "Compares every copy with the card",
                ] if needs_backup else ["The card is empty, so there is nothing to back up"]),
                f"Erases {letter}: and formats it as NTFS",
                *(["Copies your files back, compares them again, and then removes the backup"] if needs_backup else []),
            ],
        }

    # Layer 5: Explicit confirmation token required on dry_run=False
    if (confirm_token or "").strip() != expected_token:
        raise SafetyViolationError(
            f"Type {expected_token} to allow {letter}: to be erased."
        )

    manifest_path = ""
    parity_stage1_dict: dict[str, int] | None = None
    stage1_started = False
    stage1_manifest_complete = False

    try:
        # Layer 6: Stage 1 Backup + 100% pre-format parity check BEFORE Format-Volume
        if needs_backup:
            say = f"Step 1 of 4: copying {_files(used_files)} from the card to {staging_letter}:"
            _report_migration_progress(
                progress,
                pct=5.0,
                stage="stage1_backup",
                message=say,
                bytes_done=0,
                bytes_total=used_bytes,
            )
            stage1_started = True
            backup_out = _run_stage1_backup_copy(
                transport,
                target_root=target_root,
                staging_path=staging_path,
                drive_letter=letter,
                source_fs=source_fs,
                timeout=effective_timeout,
                copy_chunk_bytes=copy_chunk_bytes,
                watch=_Watch(progress, "stage1_backup", say, 5, 30, used_bytes, 2) if progress is not None else None,
            )
            manifest_path = str(backup_out.get("manifest_path") or "")
            stage1_manifest_complete = True

            if pre_format_verify_hook is not None:
                pre_format_verify_hook(target_root, staging_path)

            say = "Step 2 of 4: comparing the copies with the card"
            _report_migration_progress(
                progress,
                pct=30.0,
                stage="stage1_verify_parity",
                message=say,
                bytes_done=0,
                bytes_total=used_bytes,
            )
            p1 = _verify_remote_tree_parity(
                transport,
                volume_root=target_root,
                staging_path=staging_path,
                expected_files=used_files,
                expected_bytes=used_bytes,
                phase_label="Pre-format",
                timeout=parity_timeout,
                copy_chunk_bytes=copy_chunk_bytes,
                pre_format_full_sha_max_bytes=pre_format_full_sha_max_bytes,
                watch=_Watch(progress, "stage1_verify_parity", say, 30, 50, used_bytes, 2) if progress is not None else None,
            )
            parity_stage1_dict = {
                "source_files": p1.source_files,
                "source_bytes": p1.source_bytes,
                "dest_files": p1.dest_files,
                "dest_bytes": p1.dest_bytes,
            }

        # The backup can take hours, so repeat every check that may have gone stale.
        _assert_still_safe_to_format(
            transport,
            letter,
            identity,
            source_fs=source_fs,
            has_xbox_dirs=has_xbox_dirs or bool(usage.get("has_xbox_dirs")),
            target_root_override=eff_root_override,
            timeout=probe_timeout,
        )
        if needs_backup:
            _assert_volume_unchanged_since_backup(
                transport,
                target_root=target_root,
                staging_path=staging_path,
                timeout=max(600, int(probe_timeout)),
            )

        # Stage 2: Format-Volume -DriveLetter <L> -FileSystem NTFS + *S-1-5-11 Modify ACL
        _report_migration_progress(
            progress,
            pct=50.0,
            stage="stage2_format",
            message=f"{'Step 3 of 4: erasing' if needs_backup else 'Erasing'} {letter}: and formatting it as NTFS",
            bytes_done=0,
            bytes_total=used_bytes,
        )
    except JobCancelledError:
        if stage1_started:
            _remove_staging_directory(transport, staging_path)
        raise
    except BaseException:
        if stage1_started and not stage1_manifest_complete:
            _remove_staging_directory(transport, staging_path)
        raise

    fmt_res = transport.run_powershell(_build_format_volume_ps(letter, effective_label, identity), timeout=format_timeout)
    clean_fmt_stdout = _strip_clixml(fmt_res.stdout or "").strip()
    fmt_ok = False
    fmt_err = ""
    if fmt_res.ok and clean_fmt_stdout:
        try:
            fmt_json = json.loads(clean_fmt_stdout)
            fmt_ok = bool(fmt_json.get("ok")) and str(fmt_json.get("fs") or "").upper() == "NTFS"
            if not fmt_ok:
                fmt_err = f"it is {fmt_json.get('fs') or 'not readable'} instead of NTFS"
        except json.JSONDecodeError:
            fmt_ok = False
            fmt_err = "Windows gave no clear answer"
    else:
        fmt_err = (
            _strip_clixml(fmt_res.stderr or "")
            or clean_fmt_stdout
            or "Windows reported an error"
        ).strip()

    if not fmt_ok:
        return {
            "ok": False,
            "dry_run": False,
            "stage_failed": "format_volume",
            "drive_letter": letter,
            "previous_fs": source_fs,
            "staging_drive": staging_letter,
            "staging_path": staging_path if needs_backup else "",
            "manifest_path": manifest_path,
            "staging_preserved": needs_backup,
            "staging_cleaned": False,
            "files_backed_up": used_files,
            "bytes_backed_up": used_bytes,
            "error": (
                f"{letter}: could not be formatted ({fmt_err}). "
                + (
                    f"If the card now looks empty, your files are safe in the backup at {staging_path}. {_RESUME_HINT}"
                    if needs_backup
                    else "It was already empty, so no files were lost."
                )
            ),
        }

    # Layer 7: Stage 3 Restore back to NTFS <L>:\ + Write-VolumeCache + 100% full-card SHA-256 parity check.
    # Once Format-Volume has wiped the card, post-format stages set allow_cancel=False so restore always completes.
    parity_stage3_dict: dict[str, int] | None = None
    staging_cleaned = False
    staging_preserved = False
    completion_warnings: list[str] = []

    if needs_backup:
        say = "Step 4 of 4: putting your files back. Keep the charger plugged in"
        _report_migration_progress(
            progress,
            pct=55.0,
            stage="stage3_restore",
            message=say,
            bytes_done=0,
            bytes_total=used_bytes,
            allow_cancel=False,
        )
        _run_stage3_restore_copy(
            transport,
            target_root=target_root,
            staging_path=staging_path,
            timeout=effective_timeout,
            copy_chunk_bytes=copy_chunk_bytes,
            watch=_Watch(progress, "stage3_restore", say, 55, 85, used_bytes, 1, can_stop=False) if progress is not None else None,
        )

        flushed = _flush_volume_cache(transport, letter)

        if post_restore_verify_hook is not None:
            post_restore_verify_hook(target_root, staging_path)

        say = "Step 4 of 4: checking the files on the card. Keep the charger plugged in"
        passes = 2 if used_bytes < max(0, int(pre_format_full_sha_max_bytes)) else 1
        _report_migration_progress(
            progress,
            pct=85.0,
            stage="stage3_verify_parity",
            message=say,
            bytes_done=0,
            bytes_total=used_bytes,
            allow_cancel=False,
        )
        p3 = _verify_remote_tree_parity(
            transport,
            volume_root=target_root,
            staging_path=staging_path,
            expected_files=used_files,
            expected_bytes=used_bytes,
            phase_label="Post-restore",
            timeout=parity_timeout,
            copy_chunk_bytes=copy_chunk_bytes,
            pre_format_full_sha_max_bytes=pre_format_full_sha_max_bytes,
            watch=_Watch(progress, "stage3_verify_parity", say, 85, 99, used_bytes, passes, can_stop=False)
            if progress is not None else None,
        )
        parity_stage3_dict = {
            "source_files": p3.source_files,
            "source_bytes": p3.source_bytes,
            "dest_files": p3.dest_files,
            "dest_bytes": p3.dest_bytes,
        }

        if keep_staging_backup or not flushed:
            if not flushed:
                completion_warnings.append(
                    f"Windows did not confirm that all data reached the card, so the backup was kept at {staging_path}. "
                    "Safely eject and reinsert the card, check your files, then delete the backup."
                )
            staging_preserved = True
            staging_cleaned = False
        else:
            staging_cleaned = _remove_staging_directory(transport, staging_path, timeout=max(120, effective_timeout))
            staging_preserved = not staging_cleaned

    _report_migration_progress(
        progress,
        pct=100.0,
        stage="completed",
        message=f"{letter}: is now an NTFS card." + (f" {_files(used_files)} put back and checked." if used_files else ""),
        bytes_done=used_bytes,
        bytes_total=used_bytes,
        allow_cancel=False,
    )

    return {
        "ok": True,
        "dry_run": False,
        "drive_letter": letter,
        "previous_fs": source_fs,
        "new_fs": "NTFS",
        "volume_label": effective_label,
        "files_migrated": used_files,
        "bytes_migrated": used_bytes,
        "empty_dirs_migrated": empty_dirs,
        "staging_drive": staging_letter,
        "staging_path": staging_path if needs_backup else "",
        "manifest_path": manifest_path,
        "effective_timeout_seconds": effective_timeout,
        "staging_cleaned": staging_cleaned,
        "staging_preserved": staging_preserved,
        "parity_stage1": parity_stage1_dict,
        "parity_stage3": parity_stage3_dict,
        "warnings": completion_warnings,
    }


def _find_pending_sd_restores(
    transport: HandheldTransport,
    letter: str,
    roots: list[str],
    *,
    timeout: int,
) -> list[dict[str, Any]]:
    """List verified staging backups for one drive letter, newest first."""
    py = "import json, os, re\n" + _REMOTE_WIN_LONG_PATH_PREAMBLE + (
        """
found = []
for root in json.loads(%s):
    if not os.path.isdir(lp(root)):
        continue
    for name in os.listdir(lp(root)):
        path = os.path.join(root, name)
        if not re.fullmatch(%s + r"_to_ntfs_\\d{8}_\\d{6}", name) or os.path.islink(lp(path)):
            continue
        try:
            with open(lp(os.path.join(path, "manifest.json")), "r", encoding="utf-8") as fh:
                m = json.load(fh)
        except (OSError, ValueError):
            continue
        if m.get("action") == "sd_ntfs_migration" and m.get("drive_letter") == %s and isinstance(m.get("entries"), list):
            found.append({
                "staging_path": path,
                "created_at": str(m.get("created_at") or ""),
                "files": len(m["entries"]),
                "bytes": int(m.get("source_bytes") or 0),
            })
found.sort(key=lambda f: os.path.basename(f["staging_path"]), reverse=True)
print(json.dumps({"ok": True, "pending": found}))
""" % (json.dumps(json.dumps(roots)), json.dumps(letter), json.dumps(letter))  # noqa: UP031
    )
    res = transport.run_python(py, timeout=timeout)
    parsed = parse_remote_json_result(res, "Could not look for interrupted card backups.", require_ok=True)
    pending = parsed.get("pending")
    return [p for p in pending if isinstance(p, dict)] if isinstance(pending, list) else []


def preview_or_resume_sd_restore(
    transport: HandheldTransport,
    *,
    drive_letter: str,
    staging_path: str = "",
    dry_run: bool = True,
    keep_staging_backup: bool = False,
    timeout: int = 3600,
    probe_timeout: int = 45,
    drive_root_overrides: dict[str, str] | None = None,
    progress: Any | None = None,
) -> dict[str, Any]:
    """Finish copying a verified backup onto a card whose migration was interrupted after formatting.

    Never formats and never replaces a file already on the card that differs from the backup.
    """
    letter = assert_safe_drive_letter(drive_letter)
    preflight = _run_preflight(transport, letter, timeout=probe_timeout)
    target = preflight.get("target") if isinstance(preflight.get("target"), dict) else {}
    volumes = [v for v in (preflight.get("volumes") or []) if isinstance(v, dict)]
    system_drive = str(preflight.get("system_drive") or "C").strip().upper() or "C"
    if letter in ("C", system_drive) or not target.get("exists") or bool(target.get("is_os_volume")):
        raise SafetyViolationError(f"Drive {letter}: is not an available card.")
    if str(target.get("fs") or "").strip().upper() != "NTFS":
        raise SafetyViolationError(f"Drive {letter}: is not NTFS, so no conversion stopped partway.")

    roots = sorted(
        {
            _resolve_staging_directory(
                str(v.get("letter") or "").strip().upper(),
                letter,
                system_drive=system_drive,
                user_profile=str(preflight.get("user_profile") or ""),
                stamp="x",
                drive_root_overrides=drive_root_overrides,
            ).removesuffix(f"{letter}_to_ntfs_x").rstrip("\\/")
            for v in volumes
            if str(v.get("letter") or "").strip().upper() not in ("", letter)
        }
    )
    pending = _find_pending_sd_restores(transport, letter, roots, timeout=max(60, int(probe_timeout)))
    wanted = staging_path.strip()
    chosen = next((p for p in pending if not wanted or str(p.get("staging_path")) == wanted), None)
    if chosen is None:
        raise SafetyViolationError(f"No unfinished conversion was found for {letter}:, so there is nothing to restore.")

    source = str(chosen["staging_path"])
    files = int(chosen.get("files") or 0)
    total = int(chosen.get("bytes") or 0)
    out: dict[str, Any] = {
        "ok": True,
        "dry_run": dry_run,
        "drive_letter": letter,
        "staging_path": source,
        "files": files,
        "bytes": total,
        "created_at": str(chosen.get("created_at") or ""),
        "other_backups": [str(p.get("staging_path")) for p in pending if p is not chosen],
    }
    if dry_run:
        return out
    if preflight.get("on_ac") is not True:
        raise SafetyViolationError("Plug the handheld into its charger before restoring the card.")

    target_root = _resolve_target_root_path(letter, drive_root_overrides)
    eff_timeout = compute_effective_transfer_timeout(timeout, total)
    with device_operation(transport, "storage.resume_sd_restore"):
        def watch(stage: str, message: str, start: float, end: float, passes: int) -> _Watch | None:
            if progress is None:
                return None
            _report_migration_progress(progress, pct=start, stage=stage, message=message, bytes_total=total, allow_cancel=False)
            return _Watch(progress, stage, message, start, end, total, passes, can_stop=False)

        _run_stage3_restore_copy(
            transport, target_root=target_root, staging_path=source, timeout=eff_timeout,
            watch=watch("stage3_restore", "Step 1 of 2: putting your files back. Keep the charger plugged in", 5, 70, 1),
        )
        flushed = _flush_volume_cache(transport, letter)
        _verify_remote_tree_parity(
            transport,
            volume_root=target_root,
            staging_path=source,
            expected_files=files,
            expected_bytes=total,
            phase_label="Post-restore",
            timeout=max(180, 2 * eff_timeout),
            watch=watch(
                "stage3_verify_parity", "Step 2 of 2: checking the files on the card. Keep the charger plugged in",
                70, 99, 2 if total < DEFAULT_PRE_FORMAT_FULL_SHA_MAX_BYTES else 1,
            ),
        )
        cleaned = False
        if flushed and not keep_staging_backup:
            cleaned = _remove_staging_directory(transport, source, timeout=max(120, eff_timeout))
    out["staging_cleaned"] = cleaned
    out["staging_preserved"] = not cleaned
    return out
