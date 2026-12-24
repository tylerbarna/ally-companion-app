"""Safe remote unstick tool for frozen fullscreen games and hung third-party launchers."""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import PureWindowsPath
from typing import Any

from ally_companion.safety import SafetyViolationError, local_iso_now, lost_connection
from ally_companion.transport.base import HandheldTransport

# Windows reserves PIDs 0..4 for System Idle Process and kernel System process.
_WINDOWS_SYSTEM_PID_CEILING = 4

PROTECTED_PROCESS_EXACT_STEMS: frozenset[str] = frozenset(
    {
        "system",
        "idle",
        "registry",
        "memory compression",
        "explorer",
        "dwm",
        "csrss",
        "winlogon",
        "wininit",
        "services",
        "lsass",
        "svchost",
        "smss",
        "sihost",
        "taskhostw",
        "ctfmon",
        "conhost",
        "sshd",
        "ssh-agent",
        "tailscale",
        "tailscaled",
        "tailscale-ipn",
        "msmpeng",
        "nissrv",
        "acpowernotification",
        "rogscreenmanager",
        "cmd",
        "xboxpcapp",
        "audiodg",
        "fontdrvhost",
        "searchhost",
        "startmenuexperiencehost",
        "shellexperiencehost",
        "textinputhost",
    }
)

PROTECTED_PROCESS_PREFIXES: tuple[str, ...] = (
    "securityhealth",
    "armourycrate",
    "asus",
    "legionspace",
    "msicenter",
    "python",
    "powershell",
    "pwsh",
    "ally-companion",
    "allycompanion",
    "gamingservices",
    "tailscale",
    "windowsdefender",
    "myasus",
    "lenovo",
)

# Installers, updaters, and firmware or driver tools: killing one mid-write can brick hardware or
# leave Windows half-updated. Matched against the lowercase process stem on host and handheld.
MAINTENANCE_PROCESS_PATTERN = (
    r"install|unins\d|uninst|updat|upgrad|firmware|chipset|msiexec|wusa|dism|rufus"
    r"|^setup|setup$|setup[_ .-]?(?:x?64|x?86)|flash(?:tool|util)|winflash|afuwin|h2offt"
    r"|^bios|bios(?:renewal|tool|util)|(?:^|[^a-z])(?:fw|bios|uefi)(?:$|[^a-z])"
    r"|drivers?[_ .-]?(?:pack|booster|easy|store|tool)"
)
# Software running from the user temp folder is almost always an unpacked installer.
_MAINTENANCE_PATH_PATTERN = r"\\appdata\\local\\temp\\"
# Installed games may legitimately match the name pattern (such as a game called "Update").
_GAME_CONTENT_PATH_PATTERN = r"\\(?:steamapps\\common|xboxgames)\\"

KNOWN_GAME_AND_LAUNCHER_DIR_MARKERS: tuple[str, ...] = (
    r"steam\steamapps\common",
    r"steamapps\common",
    "xboxgames",
    "epic games",
    "gog galaxy",
    "emulation",
    "retroarch",
    "eden",
    "ryujinx",
    "ea desktop",
    "ubisoft",
    "battle.net",
)

_PROTECTED_ROOT_SUBPATHS: tuple[str, ...] = (
    "windows",
    r"programdata\ssh",
    r"program files\asus",
    r"program files (x86)\asus",
    r"program files\lenovo\legionspace",
    r"program files (x86)\lenovo\legionspace",
    r"program files\msi",
    r"program files (x86)\msi",
    "amd",
    "nvidia",
    "intel",
    r"program files\amd",
    r"program files (x86)\amd",
    r"program files\nvidia corporation",
    r"program files (x86)\nvidia corporation",
    r"program files\intel",
    r"program files (x86)\intel",
)

_COMPACT_PROTECTED_EXACT_STEMS: frozenset[str] = frozenset(
    re.sub(r"[\s_-]+", "", s) for s in PROTECTED_PROCESS_EXACT_STEMS
)

_SHORTNAME_SYSTEM_RE = re.compile(
    r"^(?:window|winnt|progra)[a-z0-9_$-]*~\d+$",
    re.IGNORECASE,
)
_WIN_DRIVE_PATH_RE = re.compile(r"^[A-Za-z]:\\")

_LIST_USER_PROCESSES_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$cimPaths = @{}
try {
    foreach ($cp in @(Get-CimInstance Win32_Process -Filter 'SessionId > 0' -ErrorAction SilentlyContinue)) {
        if ($null -ne $cp.ProcessId -and $cp.ExecutablePath) {
            $cimPaths[[int]$cp.ProcessId] = [string]$cp.ExecutablePath
        }
    }
} catch {}

$items = New-Object System.Collections.Generic.List[object]
foreach ($p in @(Get-Process -ErrorAction SilentlyContinue)) {
    if ($null -eq $p) { continue }
    $pidVal = [int]$p.Id
    $sessVal = [int]$p.SessionId
    if ($pidVal -le 4 -or $sessVal -le 0) { continue }

    $exePath = ''
    try { $exePath = [string]$p.Path } catch { $exePath = '' }
    if (-not $exePath -and $cimPaths.ContainsKey($pidVal)) {
        $exePath = [string]$cimPaths[$pidVal]
    }

    $title = ''
    try { $title = [string]$p.MainWindowTitle } catch { $title = '' }

    $resp = $true
    try { $resp = [bool]$p.Responding } catch { $resp = $true }

    $memMb = 0.0
    try { $memMb = [Math]::Round(([double]$p.WorkingSet64 / 1048576.0), 1) } catch { $memMb = 0.0 }

    $items.Add([pscustomobject]@{
        pid = $pidVal
        process_name = [string]$p.ProcessName
        session_id = $sessVal
        window_title = $title
        responding = $resp
        exe_path = $exePath
        memory_mb = $memMb
    })
}
# @($items) throws "Argument types do not match" for a List[object] in Windows PowerShell 5.1.
ConvertTo-Json -InputObject $items.ToArray() -Compress -Depth 4
"""


def normalize_process_stem(process_name: str) -> str:
    """Normalize a Windows process name or filename to its lowercase stem without ``.exe``."""
    cleaned = (process_name or "").strip()
    if not cleaned:
        return ""
    norm = cleaned.replace("/", "\\")
    leaf = norm.rsplit("\\", 1)[-1].strip().lower()
    if leaf.endswith(".exe"):
        leaf = leaf[:-4].strip()
    return leaf


def _normalize_windows_exe_path(exe_path: str) -> str:
    raw = (exe_path or "").strip()
    if not raw or "\x00" in raw:
        return ""
    cleaned = raw.replace("/", "\\")
    for nt_prefix in ("\\\\?\\", "\\??\\"):
        cleaned = cleaned.removeprefix(nt_prefix)
    return cleaned


def is_protected_executable_path(
    exe_path: str,
    *,
    require_verified_path: bool = True,
) -> tuple[bool, str]:
    """Return ``(True, reason)`` if an executable path lies in protected OS/SSH/OEM directories."""
    cleaned = _normalize_windows_exe_path(exe_path)
    if not cleaned:
        if require_verified_path:
            return True, "Executable path could not be verified for target process."
        return False, ""

    if cleaned.startswith("\\\\") or not _WIN_DRIVE_PATH_RE.match(cleaned):
        return True, f"Non-local or non-drive-qualified executable path blocked: {exe_path!r}"

    win_p = PureWindowsPath(cleaned)
    raw_segments = [seg for seg in cleaned.split("\\") if seg]
    if ".." in win_p.parts or len(raw_segments) < 2:
        return True, f"Invalid or traversing executable path blocked: {exe_path!r}"

    canon_segments: list[str] = []
    for idx, seg in enumerate(raw_segments):
        if idx == 0 and len(seg) == 2 and seg[1] == ":" and seg[0].isalpha():
            canon_segments.append(seg.lower())
            continue
        stripped = seg.rstrip(". ").lower()
        if not stripped:
            return True, f"Malformed executable path segment blocked: {exe_path!r}"
        if _SHORTNAME_SYSTEM_RE.match(seg) or _SHORTNAME_SYSTEM_RE.match(stripped):
            return True, f"DOS 8.3 system shortname path blocked: {exe_path!r}"
        canon_segments.append(stripped)

    rel_after_drive = "\\".join(canon_segments[1:])
    for protected_sub in _PROTECTED_ROOT_SUBPATHS:
        if rel_after_drive == protected_sub or rel_after_drive.startswith(f"{protected_sub}\\"):
            return True, f"Protected system or vendor binary path cannot be terminated: {exe_path}"

    return False, ""


def is_protected_process_stem(process_name: str) -> tuple[bool, str]:
    """Return ``(True, reason)`` if ``process_name`` matches a protected OS, SSH, or OEM stem."""
    stem = normalize_process_stem(process_name)
    if not stem:
        return True, "Process name cannot be empty."
    compact_stem = re.sub(r"[\s_-]+", "", stem)
    if stem in PROTECTED_PROCESS_EXACT_STEMS or compact_stem in _COMPACT_PROTECTED_EXACT_STEMS:
        return True, f"Process {process_name!r} is a protected system or shell component."
    for prefix in PROTECTED_PROCESS_PREFIXES:
        compact_prefix = re.sub(r"[\s_-]+", "", prefix.lower())
        if stem.startswith(prefix) or (compact_prefix and compact_stem.startswith(compact_prefix)):
            return (
                True,
                f"Process {process_name!r} belongs to protected handheld, security, or tool software.",
            )
    return False, ""


def is_maintenance_process(process_name: str, exe_path: str) -> bool:
    """Return True for installers, updaters, and BIOS, firmware, or driver tools."""
    path = _normalize_windows_exe_path(exe_path).lower()
    if re.search(_GAME_CONTENT_PATH_PATTERN, path):
        return False
    return bool(
        re.search(MAINTENANCE_PROCESS_PATTERN, normalize_process_stem(process_name))
        or re.search(_MAINTENANCE_PATH_PATTERN, path)
    )


def is_protected_process(
    *,
    pid: int,
    process_name: str,
    exe_path: str = "",
    session_id: int | None = None,
    require_verified_path: bool = False,
) -> tuple[bool, str]:
    """Evaluate PID, session ID, process stem, and executable path safety invariants."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= _WINDOWS_SYSTEM_PID_CEILING:
        return True, f"System or invalid PID {pid!r} cannot be targeted."

    if session_id is not None and (isinstance(session_id, bool) or int(session_id) <= 0):
        return True, f"Session 0 service process (PID {pid}) cannot be terminated."

    raw_name = (process_name or "").strip()
    if not raw_name or any(ord(ch) < 32 for ch in raw_name):
        return True, f"Invalid process name: {process_name!r}"

    if ("\\" in raw_name or "/" in raw_name) and _WIN_DRIVE_PATH_RE.match(
        raw_name.replace("/", "\\")
    ):
        path_blocked, path_reason = is_protected_executable_path(
            raw_name,
            require_verified_path=True,
        )
        if path_blocked:
            return True, path_reason

    stem_blocked, stem_reason = is_protected_process_stem(raw_name)
    if stem_blocked:
        return True, stem_reason

    if exe_path or require_verified_path:
        path_blocked, path_reason = is_protected_executable_path(
            exe_path,
            require_verified_path=require_verified_path,
        )
        if path_blocked:
            return True, path_reason

    # Needs the path to tell a game from an installer; the handheld repeats this check before closing.
    if exe_path and is_maintenance_process(raw_name, exe_path):
        return (
            True,
            f"Process {process_name!r} looks like an installer, updater, or firmware tool and cannot be closed.",
        )

    return False, ""


def is_known_game_or_launcher_path(exe_path: str) -> bool:
    """Return True if ``exe_path`` is a non-protected path under a known game/launcher root."""
    path_blocked, _ = is_protected_executable_path(exe_path, require_verified_path=True)
    if path_blocked:
        return False

    cleaned = _normalize_windows_exe_path(exe_path)
    segments = [seg.rstrip(". ").lower() for seg in cleaned.split("\\") if seg]
    if len(segments) < 3:
        return False
    # Exclude the executable filename itself when matching parent directory markers.
    dir_chain = "\\" + "\\".join(segments[1:-1]) + "\\"
    for marker in KNOWN_GAME_AND_LAUNCHER_DIR_MARKERS:
        needle = "\\" + marker.lower().strip("\\") + "\\"
        if needle in dir_chain:
            return True
    return False


def filter_closable_processes(
    raw_processes: Iterable[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Filter raw process records down to safe, user-session games, launchers, and windowed apps."""
    closable: list[dict[str, Any]] = []

    for entry in raw_processes:
        if not isinstance(entry, dict):
            continue
        raw_pid = entry.get("pid")
        raw_sess = entry.get("session_id")
        if isinstance(raw_pid, bool) or isinstance(raw_sess, bool):
            continue
        try:
            pid_val = int(raw_pid)  # type: ignore[arg-type]
            sess_val = int(raw_sess)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue

        if pid_val <= _WINDOWS_SYSTEM_PID_CEILING or sess_val <= 0:
            continue

        proc_name = str(entry.get("process_name") or "").strip()
        exe_path = str(entry.get("exe_path") or "").strip()
        window_title = str(entry.get("window_title") or "").strip()
        responding = bool(entry.get("responding", True))

        blocked, _ = is_protected_process(
            pid=pid_val,
            process_name=proc_name,
            exe_path=exe_path,
            session_id=sess_val,
            require_verified_path=True,
        )
        if blocked:
            continue

        known_game_dir = is_known_game_or_launcher_path(exe_path)
        has_window_or_hung = bool(window_title) or (not responding)
        if not (has_window_or_hung or known_game_dir):
            continue

        try:
            mem_mb = round(float(entry.get("memory_mb") or 0.0), 1)
        except (TypeError, ValueError):
            mem_mb = 0.0

        stem = normalize_process_stem(proc_name)
        display_proc = proc_name if proc_name.lower().endswith(".exe") else f"{proc_name}.exe"

        closable.append(
            {
                "pid": pid_val,
                "process_name": display_proc,
                "process_stem": stem,
                "window_title": window_title,
                "responding": responding,
                "status_label": "Not Responding" if not responding else "Running",
                "session_id": sess_val,
                "exe_path": exe_path,
                "is_known_game_or_launcher": known_game_dir,
                "memory_mb": mem_mb,
            }
        )

    closable.sort(
        key=lambda item: (
            bool(item["responding"]),
            not bool(item["is_known_game_or_launcher"]),
            -float(item["memory_mb"]),
            item["process_stem"],
            int(item["pid"]),
        )
    )
    return closable


def _build_close_process_powershell(
    *,
    pid: int,
    expected_stem: str,
    force: bool,
    graceful_wait_ms: int,
) -> str:
    expected_hex = expected_stem.encode("utf-8").hex()
    exact_json_b64 = (
        json.dumps(sorted(PROTECTED_PROCESS_EXACT_STEMS)).encode("utf-8").hex()
    )
    prefix_json_b64 = (
        json.dumps(list(PROTECTED_PROCESS_PREFIXES)).encode("utf-8").hex()
    )
    maintenance_hex = MAINTENANCE_PROCESS_PATTERN.encode("utf-8").hex()
    force_literal = "$true" if force else "$false"
    wait_ms = max(100, int(graceful_wait_ms))

    return rf"""
$ErrorActionPreference = 'Stop'
function ConvertFrom-HexUtf8([string]$hexStr) {{
    $len = $hexStr.Length / 2
    $bytes = New-Object byte[] $len
    for ($i = 0; $i -lt $len; $i++) {{
        $bytes[$i] = [Convert]::ToByte($hexStr.Substring($i * 2, 2), 16)
    }}
    return [System.Text.Encoding]::UTF8.GetString($bytes)
}}

$targetPid = {int(pid)}
$expectedStem = ConvertFrom-HexUtf8 '{expected_hex}'
$blockedExact = ConvertFrom-HexUtf8 '{exact_json_b64}' | ConvertFrom-Json
$blockedPrefixes = ConvertFrom-HexUtf8 '{prefix_json_b64}' | ConvertFrom-Json
$maintenancePattern = ConvertFrom-HexUtf8 '{maintenance_hex}'
$forceClose = {force_literal}
$waitMs = {wait_ms}

if ($targetPid -le 4) {{
    @{{ ok = $false; error_code = 'protected_pid'; error = "System PID $targetPid cannot be targeted." }} | ConvertTo-Json -Compress
    exit 0
}}

$proc = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
if ($null -eq $proc) {{
    @{{
        ok = $true
        closed = $true
        already_exited = $true
        forced = $false
        graceful_attempted = $false
        method = 'already_exited'
        pid = $targetPid
        process_name = $expectedStem
    }} | ConvertTo-Json -Compress
    exit 0
}}

$actualPid = [int]$proc.Id
$sessId = [int]$proc.SessionId
$actualName = [string]$proc.ProcessName
$actualStem = ($actualName.Trim().ToLowerInvariant() -replace '\.exe$', '')

if ($sessId -le 0) {{
    @{{
        ok = $false
        error_code = 'session_zero'
        error = "Refusing to terminate Session 0 service process $actualName (PID $actualPid)."
        actual_process_name = $actualName
        session_id = $sessId
    }} | ConvertTo-Json -Compress
    exit 0
}}

if ($actualStem -ne $expectedStem) {{
    @{{
        ok = $false
        error_code = 'pid_reuse_mismatch'
        error = "PID $actualPid now belongs to '$actualName' instead of '$expectedStem'; aborting to prevent closing the wrong app."
        actual_process_name = $actualName
        session_id = $sessId
    }} | ConvertTo-Json -Compress
    exit 0
}}

$compactStem = ($actualStem -replace '[\s_-]+', '')
$isExactBlocked = ($blockedExact -contains $actualStem)
if (-not $isExactBlocked) {{
    foreach ($bExact in $blockedExact) {{
        if ((([string]$bExact -replace '[\s_-]+', '')) -eq $compactStem) {{
            $isExactBlocked = $true
            break
        }}
    }}
}}
if ($isExactBlocked) {{
    @{{
        ok = $false
        error_code = 'protected_process'
        error = "Process '$actualName' is protected and cannot be closed."
        actual_process_name = $actualName
        session_id = $sessId
    }} | ConvertTo-Json -Compress
    exit 0
}}
foreach ($pref in $blockedPrefixes) {{
    $prefStr = [string]$pref
    $compactPref = ($prefStr -replace '[\s_-]+', '')
    if ($actualStem.StartsWith($prefStr) -or ($compactPref -and $compactStem.StartsWith($compactPref))) {{
        @{{
            ok = $false
            error_code = 'protected_process'
            error = "Process '$actualName' belongs to protected software and cannot be closed."
            actual_process_name = $actualName
            session_id = $sessId
        }} | ConvertTo-Json -Compress
        exit 0
    }}
}}

$exePath = ''
try {{ $exePath = [string]$proc.Path }} catch {{ $exePath = '' }}
if (-not $exePath) {{
    try {{
        $cimProc = Get-CimInstance Win32_Process -Filter "ProcessId = $actualPid" -ErrorAction SilentlyContinue
        if ($cimProc -and $cimProc.ExecutablePath) {{ $exePath = [string]$cimProc.ExecutablePath }}
    }} catch {{}}
}}

if (-not $exePath) {{
    @{{
        ok = $false
        error_code = 'unverifiable_path'
        error = "Executable path for '$actualName' (PID $actualPid) could not be verified."
        actual_process_name = $actualName
        session_id = $sessId
    }} | ConvertTo-Json -Compress
    exit 0
}}

$normPath = $exePath.Trim().Replace('/', '\').ToLowerInvariant()
if ($normPath.StartsWith('\\?\')) {{ $normPath = $normPath.Substring(4) }}
elseif ($normPath.StartsWith('\??\')) {{ $normPath = $normPath.Substring(4) }}
if ($normPath -notmatch '^[a-z]:\\' -or $normPath -match '^[a-z]:\\(?:windows|programdata\\ssh|program files\\asus|program files \(x86\)\\asus|program files\\lenovo\\legionspace|program files \(x86\)\\lenovo\\legionspace|program files\\msi|program files \(x86\)\\msi|(?:program files(?: \(x86\))?\\)?(?:amd|nvidia|intel|nvidia corporation))(?:\\|$)' -or $normPath -match '(?:window|winnt|progra)[a-z0-9_$-]*~\d+') {{
    @{{
        ok = $false
        error_code = 'protected_path'
        error = "Protected binary path '$exePath' cannot be terminated."
        actual_process_name = $actualName
        exe_path = $exePath
        session_id = $sessId
    }} | ConvertTo-Json -Compress
    exit 0
}}

if ($normPath -notmatch '{_GAME_CONTENT_PATH_PATTERN}' -and ($actualStem -match $maintenancePattern -or $normPath -match '{_MAINTENANCE_PATH_PATTERN}')) {{
    @{{
        ok = $false
        error_code = 'maintenance_process'
        error = "Process '$actualName' looks like an installer, updater, or firmware tool and cannot be closed."
        actual_process_name = $actualName
        exe_path = $exePath
        session_id = $sessId
    }} | ConvertTo-Json -Compress
    exit 0
}}

$gracefulTried = $false
if (-not $forceClose) {{
    $gracefulTried = $true
    $sentClose = $false
    try {{ $sentClose = [bool]$proc.CloseMainWindow() }} catch {{ $sentClose = $false }}
    if ($sentClose) {{
        try {{ [void]$proc.WaitForExit($waitMs) }} catch {{}}
    }}
    try {{ $proc.Refresh() }} catch {{}}
    if ($proc.HasExited) {{
        @{{
            ok = $true
            closed = $true
            already_exited = $false
            forced = $false
            graceful_attempted = $true
            method = 'graceful'
            pid = $actualPid
            process_name = $actualName
            exe_path = $exePath
            session_id = $sessId
        }} | ConvertTo-Json -Compress
        exit 0
    }}
}}

$recheck = Get-Process -Id $actualPid -ErrorAction SilentlyContinue
if ($null -eq $recheck) {{
    @{{
        ok = $true
        closed = $true
        already_exited = $false
        forced = $false
        graceful_attempted = $gracefulTried
        method = 'graceful'
        pid = $actualPid
        process_name = $actualName
        exe_path = $exePath
        session_id = $sessId
    }} | ConvertTo-Json -Compress
    exit 0
}}

$recheckStem = ([string]$recheck.ProcessName).Trim().ToLowerInvariant() -replace '\.exe$', ''
if ($recheckStem -ne $expectedStem -or [int]$recheck.SessionId -le 0) {{
    @{{
        ok = $false
        error_code = 'pid_reuse_mismatch'
        error = "PID $actualPid changed to '$($recheck.ProcessName)' during close wait; aborting termination."
        actual_process_name = [string]$recheck.ProcessName
        session_id = [int]$recheck.SessionId
    }} | ConvertTo-Json -Compress
    exit 0
}}

if (-not $forceClose) {{
    $why = if ($sentClose) {{ 'is still open and may be asking to save' }} else {{ 'has no window that accepts a close request' }}
    @{{
        ok = $false
        closed = $false
        still_running = $true
        error_code = 'still_running'
        error = "'$actualName' $why. Check the handheld screen, or use Force Close (unsaved progress will be lost)."
        graceful_attempted = $true
        pid = $actualPid
        process_name = $actualName
        exe_path = $exePath
        session_id = $sessId
    }} | ConvertTo-Json -Compress
    exit 0
}}

try {{
    Stop-Process -InputObject $recheck -Force -ErrorAction Stop
}} catch {{
    try {{ $recheck.Refresh() }} catch {{}}
    if (-not $recheck.HasExited -and (Get-Process -Id $actualPid -ErrorAction SilentlyContinue)) {{
        throw
    }}
}}
@{{
    ok = $true
    closed = $true
    already_exited = $false
    forced = $true
    graceful_attempted = $gracefulTried
    method = 'forced'
    pid = $actualPid
    process_name = $actualName
    exe_path = $exePath
    session_id = $sessId
}} | ConvertTo-Json -Compress
""".strip()


def list_closable_games_and_launchers(
    transport: HandheldTransport,
    *,
    timeout: int = 20,
) -> dict[str, Any]:
    """List user-session games, launchers, and unresponsive windowed applications safe to close."""
    res = transport.run_powershell(_LIST_USER_PROCESSES_PS, timeout=timeout)
    collected_at = local_iso_now()

    raw_items: list[dict[str, Any]] = []
    parse_ok = False
    if res.ok:
        txt = (res.stdout or "").strip()
        if not txt:
            parse_ok = True
        else:
            try:
                parsed = json.loads(txt)
                if isinstance(parsed, dict):
                    raw_items = [parsed]
                    parse_ok = True
                elif isinstance(parsed, list):
                    raw_items = [x for x in parsed if isinstance(x, dict)]
                    parse_ok = True
            except json.JSONDecodeError:
                parse_ok = False

    if not res.ok or not parse_ok:
        err_msg = (res.stderr or "Could not inspect running games and launchers.").strip()
        return {
            "ok": False,
            "collected_at": collected_at,
            "error": err_msg,
            "processes": [],
            "counts": {"total": 0, "unresponsive": 0, "known_games_or_launchers": 0},
        }

    closable = filter_closable_processes(raw_items)
    counts = {
        "total": len(closable),
        "unresponsive": sum(1 for p in closable if not p["responding"]),
        "known_games_or_launchers": sum(1 for p in closable if p["is_known_game_or_launcher"]),
    }
    return {
        "ok": True,
        "collected_at": collected_at,
        "processes": closable,
        "counts": counts,
    }


def close_hung_application(
    transport: HandheldTransport,
    *,
    pid: int,
    process_name: str,
    force: bool = False,
    timeout: int = 25,
    graceful_wait_seconds: float = 2.5,
) -> dict[str, Any]:
    """Safely close a frozen game or launcher after atomic PID, name, session, and path checks.

    Args:
        transport: Active handheld transport (SSH or local Windows).
        pid: Target Windows process ID (`> 4`).
        process_name: Expected process name or stem (must match live PID to block PID-reuse races).
        force: Terminate immediately when ``True``. When ``False`` the app is only asked to close;
            if it stays open the result is ``ok: False`` with ``still_running: True``.
        timeout: Subprocess execution timeout in seconds.
        graceful_wait_seconds: Maximum wait in seconds after ``CloseMainWindow()`` before reporting back.
    """
    pre_blocked, pre_reason = is_protected_process(
        pid=pid,
        process_name=process_name,
        require_verified_path=False,
    )
    if pre_blocked:
        raise SafetyViolationError(pre_reason)

    expected_stem = normalize_process_stem(process_name)
    wait_ms = max(100, round(float(graceful_wait_seconds) * 1000.0))
    ps_script = _build_close_process_powershell(
        pid=pid,
        expected_stem=expected_stem,
        force=bool(force),
        graceful_wait_ms=wait_ms,
    )

    res = transport.run_powershell(ps_script, timeout=timeout)
    finished_at = local_iso_now()

    raw: dict[str, Any] = {}
    if res.stdout.strip():
        try:
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                raw = parsed
        except json.JSONDecodeError:
            raw = {}

    err_code = str(raw.get("error_code") or "")
    if err_code in (
        "protected_pid",
        "session_zero",
        "pid_reuse_mismatch",
        "protected_process",
        "protected_path",
        "unverifiable_path",
        "maintenance_process",
    ):
        raise SafetyViolationError(
            str(raw.get("error") or f"Safety guardrail blocked closing PID {pid}.")
        )

    # Secondary host-side verification of live process attributes returned by the transport.
    if raw and not raw.get("already_exited"):
        live_name = str(raw.get("process_name") or raw.get("actual_process_name") or "")
        live_path = str(raw.get("exe_path") or "")
        live_sess = raw.get("session_id")
        live_sess_int = int(live_sess) if isinstance(live_sess, int) and not isinstance(live_sess, bool) else None

        if live_name and normalize_process_stem(live_name) != expected_stem:
            raise SafetyViolationError("This program has closed or changed since the list was made. Refresh the list.")
        post_blocked, post_reason = is_protected_process(
            pid=pid,
            process_name=live_name or process_name,
            exe_path=live_path,
            session_id=live_sess_int,
            require_verified_path=bool(live_path or "exe_path" in raw),
        )
        if post_blocked:
            raise SafetyViolationError(post_reason)

    if not res.ok or not raw.get("ok"):
        err_msg = str(
            raw.get("error")
            or lost_connection(res, "The program may already be closed. Refresh the list to see.")
            or res.stderr
            or f"Could not close {process_name!r} (PID {pid})."
        ).strip()
        return {
            "ok": False,
            "closed": False,
            "still_running": bool(raw.get("still_running", False)),
            "error_code": err_code or "close_failed",
            "pid": pid,
            "process_name": process_name,
            "error": err_msg,
            "message": err_msg,
            "completed_at": finished_at,
        }

    return {
        "ok": True,
        "closed": bool(raw.get("closed", True)),
        "already_exited": bool(raw.get("already_exited", False)),
        "forced": bool(raw.get("forced", force)),
        "graceful_attempted": bool(raw.get("graceful_attempted", not force)),
        "method": str(raw.get("method") or ("forced" if force else "graceful")),
        "pid": int(raw.get("pid", pid)),
        "process_name": str(raw.get("process_name") or process_name),
        "exe_path": str(raw.get("exe_path") or ""),
        "completed_at": finished_at,
    }
