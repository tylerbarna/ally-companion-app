"""Streaming and emulation pre-flight diagnostics and allowlisted Session 1 app launcher."""

from __future__ import annotations

import json
from typing import Any

from ..discovery.paths import discover_environment
from ..discovery.services import SERVICE_STATE_REMOTE_SNIPPET
from ..safety import SafetyViolationError
from ..transport.base import HandheldTransport

ALLOWED_STREAMING_LAUNCH_APPS = (
    "moonlight",
    "chiaki_ng",
    "es_de",
    "emudeck",
    "xbox_app",
    "greenlight",
    "steam_bigpicture",
)

STREAMING_OPTIONS = {
    "xbox_remote_play": {
        "title": "Xbox Remote Play (Optional)",
        "summary": "Stream games directly from your Xbox console using the built-in Windows Xbox App, Better xCloud, or Greenlight.",
        "clients": [
            {"id": "xbox_app", "name": "Built-in Windows Xbox App", "notes": "Already pre-installed on Windows 11 handhelds; sign in and select Consoles -> Stream."},
            {"id": "better_xcloud", "name": "Better xCloud (Edge / Web App)", "notes": "Adds 1080p stream quality controls, sharpness filters, and gamepad overlays."},
            {"id": "greenlight", "name": "Greenlight", "notes": "Open-source standalone Xbox Remote Play & xCloud client with full gamepad navigation."},
        ],
    },
    "pc_streaming": {
        "title": "PC Game Streaming (Optional)",
        "summary": "Stream high-FPS games from your home gaming desktop PC to your handheld via Sunshine (PC) and Moonlight (handheld).",
        "ports_note": "Keep Sunshine streaming ports allowed only on Private networks and keep the Sunshine Web UI locked to your PC.",
    },
    "ps_remote_play": {
        "title": "PlayStation Remote Play (Optional)",
        "summary": "Stream from a PS4 or PS5 using chiaki-ng or the official PlayStation Remote Play app.",
    },
}

DETECT_STREAMING_REMOTE_SNIPPET = r"""
def probe_streaming_apps():
    def find_first(paths):
        for p in paths:
            if p and os.path.exists(p):
                return p
        return ""

    up = os.environ.get("USERPROFILE", "")
    lad = os.environ.get("LOCALAPPDATA", "")
    rad = os.environ.get("APPDATA", "")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pfx = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

    return {
        "moonlight": bool(find_first([
            os.path.join(pf, r"Moonlight Game Streaming\Moonlight.exe"),
            os.path.join(pfx, r"Moonlight Game Streaming\Moonlight.exe"),
        ])),
        "xbox_app_installed": bool(find_first([
            os.path.join(lad, r"Packages\Microsoft.GamingApp_8wekyb3d8bbwe"),
        ])),
        "greenlight": bool(find_first([
            os.path.join(lad, r"Programs\greenlight\Greenlight.exe"),
            shutil.which("greenlight") or "",
        ])),
        "chiaki_ng": bool(find_first([
            os.path.join(pf, r"chiaki-ng\chiaki.exe"),
            os.path.join(lad, r"Programs\chiaki-ng\chiaki.exe"),
            shutil.which("chiaki") or "",
        ])),
        "ps_remote_play": bool(find_first([
            os.path.join(pfx, r"Sony\PlayStation Remote Play\RemotePlay.exe"),
        ])),
        "emudeck": bool(find_first([
            os.path.join(lad, r"Programs\EmuDeck\EmuDeck.exe"),
            os.path.join(rad, r"EmuDeck\settings.ps1"),
        ])),
        "es_de": bool(find_first([
            os.path.join(up, r"EmuDeck\EmulationStation-DE\ES-DE.exe"),
            os.path.join(rad, r"EmuDeck\EmulationStation-DE\ES-DE.exe"),
            os.path.join(pf, r"ES-DE\ES-DE.exe"),
            os.path.join(lad, r"Programs\ES-DE\ES-DE.exe"),
        ])),
    }
"""

_PREFLIGHT_REMOTE_SNIPPET = SERVICE_STATE_REMOTE_SNIPPET + r"""
def probe_streaming_preflight():
    try:
        import winreg
    except ImportError:
        winreg = None
    import ctypes

    def _parse_moonlight_flag(val):
        if isinstance(val, bool):
            return val
        if isinstance(val, int):
            return bool(val != 0) if val in (0, 1) else val
        s = str(val or "").strip().lower()
        if s in ("true", "1", "yes", "on"):
            return True
        if s in ("false", "0", "no", "off"):
            return False
        return int(s)

    moonlight_cfg = {}
    if winreg:
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Moonlight Game Streaming Project\Moonlight",
            ) as mk:
                raw_vals = {}
                v_idx = 0
                while True:
                    try:
                        v_name, v_val, _ = winreg.EnumValue(mk, v_idx)
                        v_idx += 1
                        raw_vals[str(v_name).lower()] = (str(v_name), v_val)
                    except OSError:
                        break
                for int_key in ("fps", "bitrate", "width", "height"):
                    if int_key in raw_vals:
                        try:
                            moonlight_cfg[int_key] = int(str(raw_vals[int_key][1]).strip())
                        except (TypeError, ValueError):
                            pass
                for flag_key, out_key in (
                    ("framepacing", "framePacing"),
                    ("vsync", "vsync"),
                    ("enablevsync", "vsync"),
                ):
                    if flag_key in raw_vals and out_key not in moonlight_cfg:
                        try:
                            parsed_flag = _parse_moonlight_flag(raw_vals[flag_key][1])
                            moonlight_cfg[out_key] = parsed_flag
                            if flag_key == "framepacing":
                                moonlight_cfg["framepacing"] = parsed_flag
                        except (TypeError, ValueError):
                            pass
        except OSError:
            pass

    rad = os.environ.get("APPDATA", "")
    chiaki_cfg_present = any(
        bool(p and os.path.exists(p))
        for p in (
            os.path.join(rad, "chiaki-ng") if rad else "",
            os.path.join(rad, "Chiaki") if rad else "",
        )
    )
    if not chiaki_cfg_present and winreg:
        for sub in (r"Software\chiaki-ng", r"Software\Chiaki"):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub):
                    chiaki_cfg_present = True
                    break
            except OSError:
                continue

    gaming_services = ally_service_state("GamingServices")

    return {
        "moonlight_settings": moonlight_cfg,
        "chiaki_config_present": chiaki_cfg_present,
        "xbox_gaming_services": gaming_services,
    }
"""


def build_moonlight_handheld_tips(
    moonlight_settings: dict[str, Any],
    *,
    target_refresh_hz: int = 120,
    target_width: int = 1920,
    target_height: int = 1080,
    recommended_min_bitrate_kbps: int = 25000,
) -> list[str]:
    """Generate read-only Moonlight configuration guidance for 1080p high-refresh handheld screens."""
    if not moonlight_settings:
        return []
    tips: list[str] = []
    fps = int(moonlight_settings.get("fps") or 0)
    bitrate = int(moonlight_settings.get("bitrate") or 0)
    width = int(moonlight_settings.get("width") or 0)
    height = int(moonlight_settings.get("height") or 0)

    if 0 < fps < target_refresh_hz:
        tips.append(
            f"Moonlight is currently set to {fps} FPS. Enabling {target_refresh_hz} FPS in Moonlight settings "
            f"lets VRR handheld displays take full advantage of {target_refresh_hz}Hz streaming."
        )
    if 0 < bitrate < recommended_min_bitrate_kbps:
        mbps = round(bitrate / 1000.0, 1)
        rec_mbps = round(recommended_min_bitrate_kbps / 1000.0)
        tips.append(
            f"Moonlight video bitrate is {mbps} Mbps. Raising bitrate to {rec_mbps}+ Mbps on 5GHz/6GHz Wi-Fi "
            "reduces compression softness in fast scenes."
        )
    if width > target_width or height > target_height:
        tips.append(
            f"Moonlight stream resolution is {width}x{height}. Matching {target_width}x{target_height} saves "
            "Wi-Fi bandwidth and decode power on a 1080p handheld panel."
        )
    return tips


def inspect_streaming_and_emulation(
    transport: HandheldTransport,
    preferred_data_root: str = "",
    *,
    emulation_roots: list[str] | None = None,
    target_refresh_hz: int = 120,
    target_width: int = 1920,
    target_height: int = 1080,
    recommended_min_bitrate_kbps: int = 25000,
    timeout: int = 15,
) -> dict[str, Any]:
    """Inspect installed streaming apps, EmuDeck, ES-DE, and pre-flight settings without changing anything."""
    if emulation_roots is None:
        env = discover_environment(transport, preferred_data_root=preferred_data_root)
        roots = env.emulation_roots
    else:
        roots = list(emulation_roots)
    py = (
        "import json, os, shutil\n"
        + DETECT_STREAMING_REMOTE_SNIPPET
        + "\n"
        + _PREFLIGHT_REMOTE_SNIPPET
        + "\nprint(json.dumps({'detected': probe_streaming_apps(), 'preflight': probe_streaming_preflight()}))\n"
    )
    res = transport.run_python(py, timeout=timeout)
    detected: dict[str, Any] = {}
    preflight_raw: dict[str, Any] = {}
    if res.ok and res.stdout.strip():
        try:
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                if "detected" in parsed and isinstance(parsed["detected"], dict):
                    detected = parsed["detected"]
                    preflight_raw = dict(parsed.get("preflight") or {})
                else:
                    detected = parsed
        except json.JSONDecodeError:
            detected = {}

    ml_cfg = dict(preflight_raw.get("moonlight_settings") or {})
    preflight = {
        "moonlight_settings": ml_cfg,
        "moonlight_tips": build_moonlight_handheld_tips(
            ml_cfg,
            target_refresh_hz=target_refresh_hz,
            target_width=target_width,
            target_height=target_height,
            recommended_min_bitrate_kbps=recommended_min_bitrate_kbps,
        ),
        "chiaki_config_present": bool(preflight_raw.get("chiaki_config_present", False)),
        "xbox_gaming_services": str(preflight_raw.get("xbox_gaming_services") or "Unknown"),
    }
    return {
        "options": STREAMING_OPTIONS,
        "detected": detected,
        "preflight": preflight,
        "emulation_roots": roots,
    }


def launch_streaming_app(
    transport: HandheldTransport,
    app_id: str,
    *,
    dry_run: bool = False,
    timeout: int = 20,
    task_settle_ms: int = 350,
) -> dict[str, Any]:
    """Launch an allowlisted streaming or frontend app inside interactive Windows Session 1."""
    clean_id = (app_id or "").strip().lower()
    if clean_id not in ALLOWED_STREAMING_LAUNCH_APPS:
        raise SafetyViolationError(
            f"Unsupported streaming app '{app_id}'. Allowed apps: {', '.join(ALLOWED_STREAMING_LAUNCH_APPS)}."
        )

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "app_id": clean_id,
            "session": "interactive_session_1",
        }

    is_local = getattr(transport, "mode_name", "") == "local_handheld"
    settle_ms = max(50, int(task_settle_ms))
    ps_script = r"""
$ErrorActionPreference = 'Stop'
$appId = '%s'
$isLocal = $%s

$targetExe = ''
$targetArgs = ''

switch ($appId) {
    'moonlight' {
        foreach ($p in @(
            (Join-Path $env:ProgramFiles 'Moonlight Game Streaming\Moonlight.exe'),
            (Join-Path ${env:ProgramFiles(x86)} 'Moonlight Game Streaming\Moonlight.exe')
        )) {
            if ($p -and (Test-Path -LiteralPath $p)) { $targetExe = $p; break }
        }
    }
    'chiaki_ng' {
        foreach ($p in @(
            (Join-Path $env:ProgramFiles 'chiaki-ng\chiaki.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\chiaki-ng\chiaki.exe')
        )) {
            if ($p -and (Test-Path -LiteralPath $p)) { $targetExe = $p; break }
        }
        if (-not $targetExe) {
            $cmd = Get-Command chiaki -ErrorAction SilentlyContinue
            if ($cmd) { $targetExe = $cmd.Source }
        }
    }
    'es_de' {
        foreach ($p in @(
            (Join-Path $env:USERPROFILE 'EmuDeck\EmulationStation-DE\ES-DE.exe'),
            (Join-Path $env:APPDATA 'EmuDeck\EmulationStation-DE\ES-DE.exe'),
            (Join-Path $env:ProgramFiles 'ES-DE\ES-DE.exe'),
            (Join-Path $env:LOCALAPPDATA 'Programs\ES-DE\ES-DE.exe')
        )) {
            if ($p -and (Test-Path -LiteralPath $p)) { $targetExe = $p; break }
        }
    }
    'emudeck' {
        $p = Join-Path $env:LOCALAPPDATA 'Programs\EmuDeck\EmuDeck.exe'
        if (Test-Path -LiteralPath $p) { $targetExe = $p }
    }
    'greenlight' {
        $p = Join-Path $env:LOCALAPPDATA 'Programs\greenlight\Greenlight.exe'
        if (Test-Path -LiteralPath $p) { $targetExe = $p }
        if (-not $targetExe) {
            $cmd = Get-Command greenlight -ErrorAction SilentlyContinue
            if ($cmd) { $targetExe = $cmd.Source }
        }
    }
    'xbox_app' {
        $targetExe = 'cmd.exe'
        $targetArgs = '/c start "" "xbox:"'
    }
    'steam_bigpicture' {
        $targetExe = 'cmd.exe'
        $targetArgs = '/c start "" "steam://open/bigpicture"'
    }
}

if (-not $targetExe) {
    @{ ok = $false; app_id = $appId; error = 'This app is not installed on the handheld.' } | ConvertTo-Json -Compress
    exit 0
}

if ($isLocal) {
    if ($targetArgs) {
        Start-Process -FilePath $targetExe -ArgumentList $targetArgs | Out-Null
    } else {
        Start-Process -FilePath $targetExe | Out-Null
    }
    @{ ok = $true; app_id = $appId; launched = $targetExe; method = 'direct_session1' } | ConvertTo-Json -Compress
    exit 0
}

$taskName = "AllyCompanionLaunch_" + [guid]::NewGuid().ToString('N').Substring(0, 10)
try {
    if ($targetArgs) {
        $action = New-ScheduledTaskAction -Execute $targetExe -Argument $targetArgs
    } else {
        $action = New-ScheduledTaskAction -Execute $targetExe
    }
    $principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
    Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal -Force | Out-Null
    Start-ScheduledTask -TaskName $taskName
    Start-Sleep -Milliseconds %d
    @{ ok = $true; app_id = $appId; launched = $targetExe; method = 'scheduled_task_session1' } | ConvertTo-Json -Compress
} finally {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
}
""" % (clean_id, "true" if is_local else "false", settle_ms)  # noqa: UP031

    res = transport.run_powershell(ps_script, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        raise SafetyViolationError((res.stderr or f"Could not launch {clean_id}.").strip())
    out = json.loads(res.stdout)
    if not out.get("ok"):
        raise SafetyViolationError(str(out.get("error") or f"Could not launch {clean_id}."))
    return out
