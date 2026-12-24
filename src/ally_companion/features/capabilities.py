"""Capability readiness detection and allowlisted setup actions for optional features."""

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import http.client
import io
import ipaddress
import json
import os
import plistlib
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any

from ally_companion.app_command import own_command
from ally_companion.config import config_dir
from ally_companion.discovery.anti_cheat import ANTI_CHEAT_SCAN_REMOTE_PY
from ally_companion.discovery.installed_games import INSTALLED_GAMES_REMOTE_SNIPPET
from ally_companion.discovery.paths import DISCOVER_ENVIRONMENT_REMOTE_SNIPPET, choose_backup_root
from ally_companion.discovery.services import SERVICE_STATE_REMOTE_SNIPPET
from ally_companion.features.mods.discovery import (
    MOD_ADAPTER_ALIASES,
    VALID_MOD_ADAPTERS,
    classify_moddable_games,
    is_anti_cheat_protected,
)
from ally_companion.features.mods.sources import USER_AGENT
from ally_companion.features.streaming import DETECT_STREAMING_REMOTE_SNIPPET
from ally_companion.macos_app import LSREGISTER_BIN
from ally_companion.safety import (
    SafetyViolationError,
    assert_safe_archive_member,
    assert_safe_windows_target,
    join_remote_target_path,
    pairing_part_missing,
    sanitize_ssh_field,
)
from ally_companion.safety import (
    local_iso_now as _now_local_iso,
)
from ally_companion.transport.base import HandheldTransport
from ally_companion.transport.local_windows import LocalWindowsTransport
from ally_companion.transport.ssh import SshTransport

CAPABILITY_IDS: tuple[str, ...] = (
    "saves",
    "playtime",
    "mods",
    "emulation",
    "streaming",
    "phone_companion",
    "remote_tailscale",
)

CAPABILITY_NAMES: dict[str, str] = {
    "saves": "Save Backups",
    "playtime": "Playtime",
    "mods": "Mods",
    "emulation": "Emulation",
    "streaming": "Streaming",
    "phone_companion": "Phone App",
    "remote_tailscale": "Away From Home",
}

VERIFIED_WINGET_PACKAGES: dict[str, str] = {
    "ludusavi": "mtkennerly.ludusavi",
    "moonlight": "MoonlightGameStreamingProject.Moonlight",
    "chiaki_ng": "StreetPea.chiaki-ng",
    "retroarch": "Libretro.RetroArch",
    "tailscale": "Tailscale.Tailscale",
}

ALLOWED_CAPABILITY_ACTIONS: dict[str, tuple[str, ...]] = {
    "saves": (
        "install_ludusavi",
        "hide_capability",
        "show_capability",
    ),
    "playtime": (
        "hide_capability",
        "show_capability",
    ),
    "mods": (
        "enable_mods_workspace",
        "register_nxm_bridge",
        "locate_custom_game_dir",
        "hide_capability",
        "show_capability",
    ),
    "emulation": (
        "install_retroarch",
        "set_custom_emulation_root",
        "emudeck_installer_guide",
        "hide_capability",
        "show_capability",
    ),
    "streaming": (
        "install_moonlight",
        "install_chiaki",
        "probe_sunshine_host",
        "hide_capability",
        "show_capability",
    ),
    "phone_companion": (
        "enable_phone_companion",
        "disable_phone_companion",
        "hide_capability",
        "show_capability",
    ),
    "remote_tailscale": (
        "install_tailscale",
        "refresh_tailscale_status",
        "hide_capability",
        "show_capability",
    ),
}

_ALLOWED_ACTION_PARAMS: dict[tuple[str, str], frozenset[str]] = {
    ("saves", "install_ludusavi"): frozenset(),
    ("mods", "enable_mods_workspace"): frozenset(),
    ("mods", "register_nxm_bridge"): frozenset({"unregister", "macos_apps_dir"}),
    ("mods", "locate_custom_game_dir"): frozenset({"name", "install_dir", "adapter"}),
    ("emulation", "install_retroarch"): frozenset(),
    ("emulation", "set_custom_emulation_root"): frozenset({"path", "create_dirs"}),
    ("emulation", "emudeck_installer_guide"): frozenset(),
    ("streaming", "install_moonlight"): frozenset(),
    ("streaming", "install_chiaki"): frozenset(),
    ("streaming", "probe_sunshine_host"): frozenset({"host"}),
    ("phone_companion", "enable_phone_companion"): frozenset({"extra_hosts"}),
    ("phone_companion", "disable_phone_companion"): frozenset(),
    ("remote_tailscale", "install_tailscale"): frozenset(),
    ("remote_tailscale", "refresh_tailscale_status"): frozenset(),
    **{(cap, "hide_capability"): frozenset() for cap in CAPABILITY_IDS},
    **{(cap, "show_capability"): frozenset() for cap in CAPABILITY_IDS},
}

LUDUSAVI_GITHUB_LATEST_API = "https://api.github.com/repos/mtkennerly/ludusavi/releases/latest"
_ALLOWED_LUDUSAVI_DOWNLOAD_PREFIXES = (
    "https://github.com/mtkennerly/ludusavi/releases/download/",
    "https://objects.githubusercontent.com/",
)
_DEFAULT_MAX_RELEASE_ZIP_BYTES = 64 * 1024 * 1024
_SUNSHINE_DEFAULT_PORTS: tuple[int, int] = (47984, 47989)
_TAILSCALE_CGNAT_NET = ipaddress.IPv4Network("100.64.0.0/10")

PROBE_CAPABILITIES_REMOTE_SNIPPET = SERVICE_STATE_REMOTE_SNIPPET + r"""
def probe_capabilities_state(steam_libs_list=None, emu_roots_list=None, vols_list=None):
    import glob as _cap_glob
    import shutil as _cap_shutil

    up = os.environ.get("USERPROFILE", "")
    lad = os.environ.get("LOCALAPPDATA", "")
    rad = os.environ.get("APPDATA", "")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pfx = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

    def _isfile(p):
        try:
            return bool(p and os.path.isfile(p) and not os.path.islink(p))
        except OSError:
            return False

    def _isdir(p):
        try:
            return bool(p and os.path.isdir(p) and not os.path.islink(p))
        except OSError:
            return False

    ludu_candidates = [
        _cap_shutil.which("ludusavi") or "",
        os.path.join(lad, "Microsoft", "WinGet", "Links", "ludusavi.exe") if lad else "",
        os.path.join(lad, "Programs", "Ludusavi", "ludusavi.exe") if lad else "",
        os.path.join(pf, "Ludusavi", "ludusavi.exe") if pf else "",
    ]
    if lad:
        pkg_glob = os.path.join(lad, "Microsoft", "WinGet", "Packages", "mtkennerly.ludusavi*", "ludusavi.exe")
        ludu_candidates.extend(sorted(_cap_glob.glob(pkg_glob)))
    ludusavi_path = next((p for p in ludu_candidates if _isfile(p)), "")

    retro_candidates = [
        _cap_shutil.which("retroarch") or "",
        os.path.join(rad, "RetroArch", "retroarch.exe") if rad else "",
        os.path.join(lad, "Programs", "RetroArch", "retroarch.exe") if lad else "",
        os.path.join(lad, "Microsoft", "WinGet", "Links", "retroarch.exe") if lad else "",
        r"C:\RetroArch-Win64\retroarch.exe",
        os.path.join(up, "EmuDeck", "EmulationStation-DE", "Emulators", "RetroArch", "retroarch.exe") if up else "",
    ]
    if lad:
        ra_glob = os.path.join(lad, "Microsoft", "WinGet", "Packages", "Libretro.RetroArch*", "**", "retroarch.exe")
        retro_candidates.extend(sorted(_cap_glob.glob(ra_glob, recursive=True)))
    retroarch_path = next((p for p in retro_candidates if _isfile(p)), "")

    nxm_registered = False
    if winreg:
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\nxm\shell\open\command") as nk:
                cmd_val, _ = winreg.QueryValueEx(nk, "")
                cmd_low = str(cmd_val or "").strip().lower()
                nxm_registered = bool(
                    "ally-companion" in cmd_low or "ally_companion" in cmd_low or "allycompanion" in cmd_low
                )
        except OSError:
            nxm_registered = False

    loaders = set()
    scan_dirs = []
    for lib in (steam_libs_list or []):
        common_d = os.path.join(lib, "steamapps", "common")
        if _isdir(common_d):
            try:
                for entry in os.listdir(common_d):
                    fp = os.path.join(common_d, entry)
                    if _isdir(fp):
                        scan_dirs.append(fp)
            except OSError:
                pass
    for gdir in scan_dirs:
        if _isfile(os.path.join(gdir, "StardewModdingAPI.exe")):
            loaders.add("SMAPI")
        if _isdir(os.path.join(gdir, "BepInEx", "core")) or (
            _isfile(os.path.join(gdir, "winhttp.dll")) and _isdir(os.path.join(gdir, "BepInEx"))
        ):
            loaders.add("BepInEx")
        if _isfile(os.path.join(gdir, "Celeste.Mod.mm.dll")) or _isfile(os.path.join(gdir, "MiniInstaller.exe")):
            loaders.add("Everest")
        if any(
            _isfile(os.path.join(gdir, *sub, n, "Managed", "MMHOOK_Assembly-CSharp.dll"))
            for sub in ((), ("Content",))
            for n in ("hollow_knight_Data", "Hollow Knight_Data")
        ):
            loaders.add("Lumafly")
        if _isfile(os.path.join(gdir, "red4ext", "RED4ext.dll")):
            loaders.add("RED4ext")
        if _isfile(os.path.join(gdir, "bin", "x64", "plugins", "cyber_engine_tweaks.asi")):
            loaders.add("CET")
        if any(_isfile(os.path.join(gdir, n)) for n in ("winmm.dll", "version.dll")) and (
            _isdir(os.path.join(rad, "Balatro", "Mods")) if rad else False
        ):
            loaders.add("Lovely")
    if rad and _isdir(os.path.join(rad, "Balatro", "Mods", "lovely")):
        loaders.add("Lovely")

    emu_has_roms = False
    for er in (emu_roots_list or []):
        roms_d = os.path.join(er, "roms")
        if _isdir(roms_d):
            try:
                if any(_isdir(os.path.join(roms_d, s)) for s in os.listdir(roms_d)):
                    emu_has_roms = True
                    break
            except OSError:
                pass

    ts_exe_candidates = [
        _cap_shutil.which("tailscale") or "",
        os.path.join(pf, "Tailscale", "tailscale.exe") if pf else "",
        os.path.join(pfx, "Tailscale", "tailscale.exe") if pfx else "",
    ]
    ts_exe = next((p for p in ts_exe_candidates if _isfile(p)), "")
    ts_service_state = ally_service_state("Tailscale")
    if ts_service_state == "Not installed":
        ts_service_state = "not_installed"

    ts_backend_state = ""
    ts_ips = []
    if ts_exe:
        try:
            ts_raw = subprocess.check_output(
                [ts_exe, "status", "--json"],
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=4,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            ts_obj = json.loads(ts_raw or "{}")
            if isinstance(ts_obj, dict):
                ts_backend_state = str(ts_obj.get("BackendState") or "")
                raw_ips = ts_obj.get("TailscaleIPs")
                if isinstance(raw_ips, list):
                    ts_ips = [str(ip).strip() for ip in raw_ips if str(ip).strip()]
        except Exception:
            pass

    return {
        "local_appdata": lad,
        "ludusavi_installed": bool(ludusavi_path),
        "ludusavi_path": ludusavi_path,
        "retroarch_installed": bool(retroarch_path),
        "retroarch_path": retroarch_path,
        "emulation_has_roms": emu_has_roms,
        "installed_mod_loaders": sorted(loaders),
        "nxm_handler_registered": nxm_registered,
        "tailscale_installed": bool(ts_exe or ts_service_state in ("Running", "Stopped")),
        "tailscale_service": ts_service_state,
        "tailscale_backend_state": ts_backend_state,
        "tailscale_ips": ts_ips,
    }
"""

_STANDALONE_CAPABILITIES_PROBE = (
    DISCOVER_ENVIRONMENT_REMOTE_SNIPPET
    + INSTALLED_GAMES_REMOTE_SNIPPET
    + "\nimport glob, shutil\n"
    + DETECT_STREAMING_REMOTE_SNIPPET
    + "\n"
    + PROBE_CAPABILITIES_REMOTE_SNIPPET
    + r"""
print(json.dumps({
    "environment": {
        "username": os.environ.get("USERNAME", ""),
        "user_profile": user_profile,
        "steam_path": steam_path,
        "steam_libraries": libs,
        "xbox_roots": xbox_roots,
        "emulation_roots": emu_roots,
        "volumes": vols,
    },
    "games": scan_installed_games(libs, xbox_roots, vols, measure=False),
    "streaming_detected": probe_streaming_apps(),
    "capabilities_probe": probe_capabilities_state(libs, emu_roots, vols),
}))
"""
)


def _get_cfg_attr(config: Any, key: str, default: Any = None) -> Any:
    if config is None:
        return default
    if isinstance(config, dict):
        if key in config and config[key] is not None:
            return config[key]
        prefs = config.get("preferences")
        if isinstance(prefs, dict) and key in prefs and prefs[key] is not None:
            return prefs[key]
        return default
    val = getattr(config, key, None)
    if val is not None:
        return val
    return default


def _set_cfg_attr(config: Any, key: str, value: Any) -> None:
    if config is None:
        return
    if isinstance(config, dict):
        config[key] = value
        return
    setattr(config, key, value)


def _normalize_feature_id_set(raw: Any) -> set[str]:
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return set()
    out: set[str] = set()
    for item in raw:
        clean = str(item or "").strip().lower()
        if clean in CAPABILITY_IDS:
            out.add(clean)
    return out


def _save_backup_folder(volumes: list[dict[str, Any]], user_profile: str, config: Any) -> str:
    """The folder that save backups are written to, chosen the same way."""
    root = choose_backup_root(
        volumes, user_profile=user_profile, preferred_data_root=str(_get_cfg_attr(config, "data_root", "") or "")
    )
    return join_remote_target_path(root, "Saves")


def _detect_loaders_in_local_game_dirs(games: list[dict[str, Any]]) -> list[str]:
    """Detect mod loader markers from game entries or locally accessible install_dir paths."""
    found: set[str] = set()
    for game in games:
        if not isinstance(game, dict):
            continue
        explicit = game.get("installed_loaders") or game.get("loaders_detected")
        if isinstance(explicit, (list, tuple, set)):
            for item in explicit:
                lbl = str(item or "").strip()
                if lbl:
                    found.add(lbl)
        inst_dir = str(game.get("install_dir") or "").strip()
        if not inst_dir or not os.path.isdir(inst_dir):
            continue
        p = Path(inst_dir)
        if (p / "StardewModdingAPI.exe").is_file():
            found.add("SMAPI")
        if (p / "BepInEx" / "core").is_dir() or ((p / "winhttp.dll").is_file() and (p / "BepInEx").is_dir()):
            found.add("BepInEx")
        if (p / "Celeste.Mod.mm.dll").is_file() or (p / "MiniInstaller.exe").is_file():
            found.add("Everest")
        if any(
            (base / name / "Managed" / "MMHOOK_Assembly-CSharp.dll").is_file()
            for base in (p, p / "Content")
            for name in ("hollow_knight_Data", "Hollow Knight_Data")
        ):
            found.add("Lumafly")
        if (p / "red4ext" / "RED4ext.dll").is_file():
            found.add("RED4ext")
        if (p / "bin" / "x64" / "plugins" / "cyber_engine_tweaks.asi").is_file():
            found.add("CET")
        if any((p / name).is_file() for name in ("winmm.dll", "version.dll")):
            found.add("Lovely")
    return sorted(found)


def _extract_tailscale_cgnat_ip(raw_ips: list[Any]) -> str:
    for raw in raw_ips:
        cand = str(raw or "").strip()
        if not cand:
            continue
        try:
            addr = ipaddress.ip_address(cand)
        except ValueError:
            continue
        if isinstance(addr, ipaddress.IPv4Address) and addr in _TAILSCALE_CGNAT_NET:
            return str(addr)
    return ""


def _inspect_local_phone_companion_files(
    config: Any,
    *,
    tls_dir_override: Path | None = None,
    devices_path_override: Path | None = None,
) -> dict[str, Any]:
    explicit_cfg_dir = _get_cfg_attr(config, "config_directory", None)
    base_dir = Path(explicit_cfg_dir) if explicit_cfg_dir else config_dir()
    tls_dir = Path(tls_dir_override) if tls_dir_override is not None else (base_dir / "tls")
    cert_path = tls_dir / "agent_cert.pem"
    key_path = tls_dir / "agent_key.pem"

    tls_ready = False
    if cert_path.is_file() and key_path.is_file() and not cert_path.is_symlink() and not key_path.is_symlink():
        try:
            from ally_companion.api.tls import _is_existing_pair_valid

            tls_ready = _is_existing_pair_valid(cert_path, key_path) is not None
        except ModuleNotFoundError:
            tls_ready = cert_path.stat().st_size > 0 and key_path.stat().st_size > 0
        except OSError:
            tls_ready = False

    paired_path = (
        Path(devices_path_override)
        if devices_path_override is not None
        else (base_dir / "paired_devices.json")
    )
    paired_count = 0
    if paired_path.is_file() and not paired_path.is_symlink():
        try:
            raw_paired = json.loads(paired_path.read_text(encoding="utf-8"))
            devices = raw_paired.get("devices") if isinstance(raw_paired, dict) else []
            if isinstance(devices, list):
                paired_count = sum(
                    1
                    for d in devices
                    if isinstance(d, dict) and d.get("client_id") and not bool(d.get("revoked", False))
                )
        except (OSError, json.JSONDecodeError):
            paired_count = 0

    raw_mobile_enabled = _get_cfg_attr(config, "mobile_enabled", None)
    return {
        "mobile_enabled_raw": raw_mobile_enabled,
        "mobile_enabled": bool(raw_mobile_enabled) if raw_mobile_enabled is not None else False,
        "tls_ready": tls_ready,
        "paired_count": paired_count,
    }


def _probe_sunshine_tcp(
    transport: HandheldTransport | None,
    host: str,
    *,
    ports: tuple[int, ...] = _SUNSHINE_DEFAULT_PORTS,
    connect_timeout: float = 2.0,
    timeout: int = 10,
) -> dict[str, Any]:
    clean_host = sanitize_ssh_field(host, "PC streaming host", allow_empty=False)
    clean_ports = [int(p) for p in ports if 1 <= int(p) <= 65535]
    wait_s = max(0.3, min(10.0, float(connect_timeout)))

    if transport is not None:
        py = (
            "import json, socket\n"
            f"host = {json.dumps(clean_host)}\n"
            f"ports = {json.dumps(clean_ports)}\n"
            f"wait_s = {wait_s!r}\n"
            "results = {}\n"
            "for p in ports:\n"
            "    try:\n"
            "        with socket.create_connection((host, p), timeout=wait_s):\n"
            "            results[str(p)] = True\n"
            "    except OSError:\n"
            "        results[str(p)] = False\n"
            "print(json.dumps({'ok': True, 'ports': results}))\n"
        )
        res = transport.run_python(py, timeout=timeout)
        if res.ok and res.stdout.strip():
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads(res.stdout)
                if isinstance(parsed, dict) and isinstance(parsed.get("ports"), dict):
                    port_map = {str(k): bool(v) for k, v in parsed["ports"].items()}
                    return {
                        "host": clean_host,
                        "ports": port_map,
                        "reachable": any(port_map.values()),
                    }

    port_map_local: dict[str, bool] = {}
    for port_num in clean_ports:
        try:
            with socket.create_connection((clean_host, port_num), timeout=wait_s):
                port_map_local[str(port_num)] = True
        except OSError:
            port_map_local[str(port_num)] = False
    return {
        "host": clean_host,
        "ports": port_map_local,
        "reachable": any(port_map_local.values()),
    }


def inspect_capabilities(
    transport: HandheldTransport | None,
    config: Any,
    snapshot: dict[str, Any] | None = None,
    *,
    timeout: int = 25,
    tls_dir_override: Path | None = None,
    devices_path_override: Path | None = None,
) -> dict[str, Any]:
    """Evaluate readiness, auto-detection, prerequisites, and setup actions across all 6 optional capabilities.

    Derives directly from ``snapshot`` with zero transport round-trips when ``snapshot`` is provided,
    or runs a single batched read-only probe when ``snapshot`` is omitted and ``transport`` is active.
    """
    hidden_set = _normalize_feature_id_set(_get_cfg_attr(config, "hidden_features", None))
    enabled_set = _normalize_feature_id_set(_get_cfg_attr(config, "enabled_features", None))

    env_raw: dict[str, Any] = {}
    games_raw: list[dict[str, Any]] = []
    streaming_detected: dict[str, Any] = {}
    cap_probe: dict[str, Any] = {}

    custom_emu_root = str(_get_cfg_attr(config, "custom_emulation_root", "") or "").strip()
    safe_custom_emu = ""
    if custom_emu_root:
        with contextlib.suppress(SafetyViolationError):
            safe_custom_emu = assert_safe_windows_target(custom_emu_root)

    if isinstance(snapshot, dict):
        if isinstance(snapshot.get("environment"), dict):
            env_raw = dict(snapshot["environment"])
        if isinstance(snapshot.get("games"), list):
            games_raw = [g for g in snapshot["games"] if isinstance(g, dict)]
        st_block = snapshot.get("streaming")
        if isinstance(st_block, dict) and isinstance(st_block.get("detected"), dict):
            streaming_detected = dict(st_block["detected"])
        elif isinstance(snapshot.get("streaming_detected"), dict):
            streaming_detected = dict(snapshot["streaming_detected"])
        if isinstance(snapshot.get("capabilities_probe"), dict):
            cap_probe = dict(snapshot["capabilities_probe"])
        else:
            for k in (
                "ludusavi_installed",
                "ludusavi_path",
                "retroarch_installed",
                "retroarch_path",
                "emulation_has_roms",
                "installed_mod_loaders",
                "nxm_handler_registered",
                "tailscale_installed",
                "tailscale_service",
                "tailscale_backend_state",
                "tailscale_ips",
            ):
                if k in snapshot:
                    cap_probe[k] = snapshot[k]
    elif transport is not None:
        probe_script = (
            f"_ALLY_CUSTOM_EMU_ROOT = {json.dumps(safe_custom_emu)}\n" + _STANDALONE_CAPABILITIES_PROBE
            if safe_custom_emu
            else _STANDALONE_CAPABILITIES_PROBE
        )
        res = transport.run_python(probe_script, timeout=timeout)
        if res.ok and res.stdout.strip():
            with contextlib.suppress(json.JSONDecodeError):
                parsed = json.loads(res.stdout)
                if isinstance(parsed, dict):
                    env_raw = dict(parsed.get("environment") or {})
                    games_raw = [g for g in (parsed.get("games") or []) if isinstance(g, dict)]
                    streaming_detected = dict(parsed.get("streaming_detected") or {})
                    cap_probe = dict(parsed.get("capabilities_probe") or {})

    volumes = [v for v in (env_raw.get("volumes") or []) if isinstance(v, dict)]
    user_profile = str(env_raw.get("user_profile") or "")
    emu_roots = [str(r) for r in (env_raw.get("emulation_roots") or []) if str(r).strip()]
    if safe_custom_emu and safe_custom_emu not in emu_roots and transport is None:
        if safe_custom_emu.startswith("/") and not safe_custom_emu.startswith("//"):
            if os.path.isdir(safe_custom_emu) and not os.path.islink(safe_custom_emu):
                emu_roots = [safe_custom_emu, *emu_roots]
        else:
            emu_roots = [safe_custom_emu, *emu_roots]

    # 1. Automated Save Backups (Ludusavi)
    ludusavi_ok = bool(cap_probe.get("ludusavi_installed", False))
    ludusavi_path = str(cap_probe.get("ludusavi_path") or "")
    vault_path = _save_backup_folder(volumes, user_profile, config)
    saves_auto = ludusavi_ok
    saves_ready = saves_auto or ("saves" in enabled_set and ludusavi_ok)
    saves_hidden = "saves" in hidden_set
    saves_state = "hidden" if saves_hidden else ("ready" if saves_ready else "needs_setup")

    saves_cap: dict[str, Any] = {
        "id": "saves",
        "title": CAPABILITY_NAMES["saves"],
        "tool_label": "Ludusavi",
        "optional": True,
        "state": saves_state,
        "auto_detected": saves_auto,
        "enabled_by_preference": "saves" in enabled_set,
        "hidden": saves_hidden,
        "overview": (
            "Keep copies of your game saves, so you can go back if something goes wrong. This uses Ludusavi, "
            "a free program that knows where thousands of PC games keep their saves."
        ),
        "prerequisites": [
            {
                "id": "ludusavi_binary",
                "label": "Ludusavi",
                "ok": ludusavi_ok,
                "optional": False,
                "detail": (
                    f"Detected Ludusavi ({ludusavi_path})."
                    if (ludusavi_ok and ludusavi_path)
                    else ("Detected Ludusavi on handheld." if ludusavi_ok else "Ludusavi is not installed yet.")
                ),
            },
            {
                "id": "save_vault",
                "label": "Backup folder",
                "ok": True,
                "optional": False,
                "detail": f"Backups go to {vault_path}.",
            },
        ],
        "actions": [
            {
                "id": "install_ludusavi",
                "label": "Set Up Save Backups",
                "description": "Installs Ludusavi on the handheld.",
                "primary": True,
                "params_schema": [],
            },
        ],
        "walkthrough_steps": [
            "Choose Set Up Save Backups. It installs Ludusavi on your handheld.",
            f"Backups are kept in {vault_path}. Make sure that drive has some free space.",
            "Come back to this tab and choose Find My Saves.",
        ],
        "details": {
            "ludusavi_installed": ludusavi_ok,
            "ludusavi_path": ludusavi_path,
            "save_vault_path": vault_path,
            "winget_package_id": VERIFIED_WINGET_PACKAGES["ludusavi"],
        },
        "sub_capabilities": {},
    }

    # 2. Game Modding & Optional Nexus Integration
    user_excluded = _get_cfg_attr(config, "excluded_games", None)
    custom_targets = _get_cfg_attr(config, "custom_mod_targets", None)
    classified = classify_moddable_games(
        games_raw,
        user_excluded=user_excluded if isinstance(user_excluded, list) else None,
        custom_targets=custom_targets if isinstance(custom_targets, list) else None,
    )
    active_mod_games = classified["active"]
    probe_loaders = [str(x) for x in (cap_probe.get("installed_mod_loaders") or []) if str(x).strip()]
    local_loaders = _detect_loaders_in_local_game_dirs(active_mod_games)
    installed_loaders = sorted(set(probe_loaders) | set(local_loaders))
    has_custom_targets = bool(custom_targets and isinstance(custom_targets, list) and len(custom_targets) > 0)

    has_nexus_key = bool(str(_get_cfg_attr(config, "nexus_api_key", "") or "").strip())
    nxm_registered = bool(
        cap_probe.get("nxm_handler_registered", False)
        or _get_cfg_attr(config, "nxm_handler_registered", False)
    )
    nexus_connected = has_nexus_key or nxm_registered

    mods_auto = bool(installed_loaders or has_custom_targets)
    mods_ready = mods_auto or ("mods" in enabled_set)
    mods_hidden = "mods" in hidden_set
    mods_state = "hidden" if mods_hidden else ("ready" if mods_ready else "needs_setup")

    mods_cap: dict[str, Any] = {
        "id": "mods",
        "title": CAPABILITY_NAMES["mods"],
        "tool_label": "Add and remove game mods",
        "optional": True,
        "state": mods_state,
        "auto_detected": mods_auto,
        "enabled_by_preference": "mods" in enabled_set,
        "hidden": mods_hidden,
        "overview": (
            "Add mods to your games, turn them on and off, and undo changes. Online games with anti-cheat "
            "stay locked, because mods can get an account banned."
        ),
        "prerequisites": [
            {
                "id": "moddable_games",
                "label": "Games that can have mods",
                "ok": len(active_mod_games) > 0,
                "optional": False,
                "detail": (
                    f"Games found that can have mods: {len(active_mod_games)}."
                    if active_mod_games
                    else "None found yet. Install a game, or choose Locate Existing Game Folder."
                ),
            },
            {
                "id": "mod_loaders",
                "label": "Mod loaders",
                "ok": len(installed_loaders) > 0,
                "optional": True,
                "detail": (
                    f"Installed: {', '.join(installed_loaders)}."
                    if installed_loaders
                    else "Many games need a mod loader, a small program that starts mods. The Mods page says which one each game needs."
                ),
            },
            {
                "id": "nexus_integration",
                "label": "Nexus Mods",
                "ok": nexus_connected,
                "optional": True,
                "detail": (
                    "Connected ("
                    + ", ".join(
                        part
                        for part, flag in (("Nexus Mods key saved", has_nexus_key), ("Mod Manager Download links on", nxm_registered))
                        if flag
                    )
                    + ")."
                    if nexus_connected
                    else "You can connect Nexus Mods later. It lets you update mods and send them here from the site."
                ),
            },
        ],
        "actions": [
            {
                "id": "enable_mods_workspace",
                "label": "Turn On Mods",
                "description": "Opens the Mods page for the games on this handheld.",
                "primary": True,
                "params_schema": [],
            },
            {
                "id": "locate_custom_game_dir",
                "label": "Add Custom Game Folder",
                "description": "Adds a game that was not found, after checking that it is safe to mod.",
                "primary": False,
                "params_schema": ["name", "install_dir", "adapter"],
            },
            {
                "id": "register_nxm_bridge",
                "label": "Turn On Mod Manager Download Links",
                "description": "Lets the Mod Manager Download button on Nexus Mods send a mod to Ally Companion.",
                "primary": False,
                "params_schema": ["unregister"],
            },
        ],
        "walkthrough_steps": [
            "Choose Turn On Mods, then pick a game from the list.",
            "If the game needs a mod loader, the page says which one and how to add it. Stardew Valley needs SMAPI, for example.",
            "Choose Find Mods to search, or Add Mod for a file you already downloaded.",
        ],
        "details": {
            "moddable_game_count": len(active_mod_games),
            "excluded_game_count": len(classified["excluded"]),
            "installed_loaders": installed_loaders,
            "nexus_connected": nexus_connected,
        },
        "sub_capabilities": {
            "nexus": {
                "connected": nexus_connected,
                "has_api_key": has_nexus_key,
                "nxm_handler_registered": nxm_registered,
            }
        },
    }

    # 3. Emulation & ROM Hub (EmuDeck / ES-DE / RetroArch)
    emudeck_ok = bool(streaming_detected.get("emudeck", False))
    es_de_ok = bool(streaming_detected.get("es_de", False))
    retroarch_ok = bool(cap_probe.get("retroarch_installed", False))
    emu_has_roms = bool(cap_probe.get("emulation_has_roms", False))

    d_vol = next((v for v in volumes if str(v.get("letter") or "").strip().upper() == "D"), None)
    d_fs = str(d_vol.get("fs") or "").strip() if isinstance(d_vol, dict) else ""
    if d_vol is not None:
        sd_detail = (
            f"Drive D: is formatted as {d_fs or 'Unknown'} "
            + (
                "(works with every emulator)."
                if d_fs.upper() == "NTFS"
                else "(works with most emulators; a few need an NTFS drive)."
            )
        )
    else:
        sd_detail = "No memory card found. You can keep your games on the main drive."

    detected_emu_tools = [
        lbl
        for lbl, flag in (("EmuDeck", emudeck_ok), ("ES-DE", es_de_ok), ("RetroArch", retroarch_ok))
        if flag
    ]
    emu_auto = bool(detected_emu_tools or emu_has_roms)
    emu_ready = emu_auto or ("emulation" in enabled_set and bool(emu_roots))
    emu_hidden = "emulation" in hidden_set
    emu_state = "hidden" if emu_hidden else ("ready" if emu_ready else "needs_setup")

    emulation_cap: dict[str, Any] = {
        "id": "emulation",
        "title": CAPABILITY_NAMES["emulation"],
        "tool_label": "Retro games with EmuDeck",
        "optional": True,
        "state": emu_state,
        "auto_detected": emu_auto,
        "enabled_by_preference": "emulation" in enabled_set,
        "hidden": emu_hidden,
        "overview": (
            "Play retro games, see them by console, and copy new ones from your computer. First install "
            "EmuDeck on the handheld. It sets up the emulators for you."
        ),
        "prerequisites": [
            {
                "id": "emulator_suite",
                "label": "EmuDeck or another emulator",
                "ok": bool(detected_emu_tools),
                "optional": False,
                "detail": (
                    f"Installed: {', '.join(detected_emu_tools)}."
                    if detected_emu_tools
                    else "None is installed yet."
                ),
            },
            {
                "id": "emulation_root",
                "label": "Emulation folder",
                "ok": bool(emu_roots),
                "optional": False,
                "detail": (
                    f"Your games are in {emu_roots[0]}."
                    if emu_roots
                    else "No folder found yet. EmuDeck makes one, for example D:\\Emulation."
                ),
            },
            {
                "id": "sd_filesystem",
                "label": "Drive format",
                "ok": True,
                "optional": True,
                "detail": sd_detail,
            },
        ],
        "actions": [
            {
                "id": "install_retroarch",
                "label": "Install Only RetroArch",
                "description": "Installs RetroArch, one program that plays many older consoles.",
                "primary": True,
                "params_schema": [],
            },
            {
                "id": "set_custom_emulation_root",
                "label": "Locate Existing Folder",
                "description": "Uses an emulation folder you already have.",
                "primary": False,
                "params_schema": ["path", "create_dirs"],
            },
            {
                "id": "emudeck_installer_guide",
                "label": "Show EmuDeck Steps",
                "description": "Shows how to install EmuDeck on the handheld.",
                "primary": False,
                "params_schema": [],
            },
        ],
        "walkthrough_steps": [
            "On the handheld, download EmuDeck for Windows from emudeck.com and run it.",
            "When it asks where to keep games, choose your memory card if you have one.",
            "Come back here and choose I've Installed EmuDeck. Then use Add Games to copy games you own.",
        ],
        "details": {
            "emudeck_installed": emudeck_ok,
            "es_de_installed": es_de_ok,
            "retroarch_installed": retroarch_ok,
            "retroarch_path": str(cap_probe.get("retroarch_path") or ""),
            "emulation_roots": emu_roots,
            "sd_present": d_vol is not None,
            "sd_filesystem": d_fs,
            "winget_package_id": VERIFIED_WINGET_PACKAGES["retroarch"],
        },
        "sub_capabilities": {},
    }

    # 4. PC & Console Game Streaming (Moonlight / Sunshine / Chiaki-ng)
    moonlight_ok = bool(streaming_detected.get("moonlight", False))
    chiaki_ok = bool(streaming_detected.get("chiaki_ng", False))
    greenlight_ok = bool(streaming_detected.get("greenlight", False))
    ps_remote_ok = bool(streaming_detected.get("ps_remote_play", False))
    pc_host = str(_get_cfg_attr(config, "pc_streaming_host", "") or "").strip()

    sunshine_probe = cap_probe.get("sunshine_preflight") if isinstance(cap_probe.get("sunshine_preflight"), dict) else None
    if sunshine_probe is not None:
        sunshine_ok = bool(sunshine_probe.get("reachable", False))
        sunshine_detail = (
            f"Sunshine host {sunshine_probe.get('host', pc_host)} responded on streaming control port(s)."
            if sunshine_ok
            else f"Sunshine host {sunshine_probe.get('host', pc_host)} did not respond on TCP 47984/47989."
        )
    elif pc_host:
        sunshine_ok = True
        sunshine_detail = f"Your PC's address is {pc_host}. Choose Check PC to test it."
    else:
        sunshine_ok = False
        sunshine_detail = "Only for streaming from a PC. Enter its address below to test it."

    detected_stream_clients = [
        lbl
        for lbl, flag in (
            ("Moonlight", moonlight_ok),
            ("chiaki-ng", chiaki_ok),
            ("Greenlight", greenlight_ok),
            ("PS Remote Play", ps_remote_ok),
        )
        if flag
    ]
    streaming_auto = bool(moonlight_ok or chiaki_ok or greenlight_ok or ps_remote_ok)
    streaming_ready = streaming_auto or ("streaming" in enabled_set)
    streaming_hidden = "streaming" in hidden_set
    streaming_state = "hidden" if streaming_hidden else ("ready" if streaming_ready else "needs_setup")

    streaming_cap: dict[str, Any] = {
        "id": "streaming",
        "title": CAPABILITY_NAMES["streaming"],
        "tool_label": "Play from your PC or console",
        "optional": True,
        "state": streaming_state,
        "auto_detected": streaming_auto,
        "enabled_by_preference": "streaming" in enabled_set,
        "hidden": streaming_hidden,
        "overview": (
            "Play games that run on your gaming PC, PlayStation or Xbox, over your home Wi-Fi. Install "
            "Moonlight for a PC, or chiaki-ng for a PlayStation. The Xbox app is already on the handheld."
        ),
        "prerequisites": [
            {
                "id": "streaming_clients",
                "label": "Moonlight or chiaki-ng",
                "ok": bool(detected_stream_clients),
                "optional": False,
                "detail": (
                    f"Installed: {', '.join(detected_stream_clients)}."
                    if detected_stream_clients
                    else "Neither is installed yet."
                ),
            },
            {
                "id": "sunshine_host",
                "label": "Gaming PC address",
                "ok": sunshine_ok,
                "optional": True,
                "detail": sunshine_detail,
            },
        ],
        "actions": [
            {
                "id": "install_moonlight",
                "label": "Install Moonlight",
                "description": "Installs Moonlight on the handheld, for playing games from your gaming PC.",
                "primary": True,
                "params_schema": [],
            },
            {
                "id": "install_chiaki",
                "label": "Install chiaki-ng",
                "description": "Installs chiaki-ng on the handheld, for playing games from your PlayStation.",
                "primary": False,
                "params_schema": [],
            },
            {
                "id": "probe_sunshine_host",
                "label": "Check PC",
                "description": "Checks that the handheld can reach Sunshine on your gaming PC.",
                "primary": False,
                "params_schema": ["host"],
            },
        ],
        "walkthrough_steps": [
            "Install Moonlight to play from a PC, or chiaki-ng to play from a PlayStation 4 or 5.",
            "For a PC, install and start Sunshine on it. If Windows asks, allow it on private networks.",
            "Enter the PC's address and choose Check PC. Then open Moonlight and pair with the 4-digit PIN it shows.",
        ],
        "details": {
            "moonlight_installed": moonlight_ok,
            "chiaki_ng_installed": chiaki_ok,
            "greenlight_installed": greenlight_ok,
            "ps_remote_play_installed": ps_remote_ok,
            "pc_streaming_host": pc_host,
            "sunshine_preflight": sunshine_probe,
        },
        "sub_capabilities": {},
    }

    # 5. iPhone & Android Companion
    phone_info = _inspect_local_phone_companion_files(
        config,
        tls_dir_override=tls_dir_override,
        devices_path_override=devices_path_override,
    )
    raw_mob = phone_info["mobile_enabled_raw"]
    tls_ready = bool(phone_info["tls_ready"])
    paired_count = int(phone_info["paired_count"])
    explicitly_disabled = raw_mob is False
    phone_auto = (not explicitly_disabled) and tls_ready and (paired_count > 0 or raw_mob is True)
    phone_enabled = (raw_mob is True) or phone_auto
    phone_ready = (not explicitly_disabled) and phone_enabled and tls_ready
    phone_hidden = "phone_companion" in hidden_set
    phone_state = "hidden" if phone_hidden else ("ready" if phone_ready else "needs_setup")

    phone_cap: dict[str, Any] = {
        "id": "phone_companion",
        "title": CAPABILITY_NAMES["phone_companion"],
        "tool_label": "iPhone and Android",
        "optional": True,
        "state": phone_state,
        "auto_detected": phone_auto,
        "enabled_by_preference": bool(raw_mob is True),
        "hidden": phone_hidden,
        "overview": (
            "Use your iPhone or Android phone to check the battery, back up saves, close a frozen game, and "
            "get screenshots. Phones can't connect until you turn this on, and you can remove one at any time."
        ),
        "prerequisites": [
            {
                "id": "mobile_enabled",
                "label": "Turned on",
                "ok": phone_enabled and not explicitly_disabled,
                "optional": False,
                "detail": (
                    "Phones can connect."
                    if (phone_enabled and not explicitly_disabled)
                    else "Phones can't connect until you turn this on."
                ),
            },
            {
                "id": "tls_certificate",
                "label": "Private connection",
                "ok": tls_ready,
                "optional": False,
                "detail": (
                    "The connection to your phone is encrypted."
                    if tls_ready
                    else "Set up for you when you turn this on."
                ),
            },
            {
                "id": "paired_phones",
                "label": "Paired phones",
                "ok": paired_count > 0,
                "optional": True,
                "detail": (
                    f"Phones paired: {paired_count}."
                    if paired_count > 0
                    else "None yet. Turn this on, then scan the code with your phone."
                ),
            },
        ],
        "actions": [
            {
                "id": "enable_phone_companion",
                "label": "Turn On Phone Pairing",
                "description": "Lets phones you choose connect, and shows a code to scan.",
                "primary": True,
                "params_schema": ["extra_hosts"],
            },
            {
                "id": "disable_phone_companion",
                "label": "Turn Off Phone Pairing",
                "description": "No phone can connect until you turn it on again.",
                "primary": False,
                "params_schema": [],
            },
        ],
        "walkthrough_steps": [
            "Choose Turn On Phone Pairing. A QR code appears.",
            "Open the Ally Companion app on your phone, on the same Wi-Fi.",
            "Scan the code within two minutes.",
        ],
        "details": {
            "mobile_enabled": phone_enabled and not explicitly_disabled,
            "tls_cert_ready": tls_ready,
            "paired_devices_count": paired_count,
        },
        "sub_capabilities": {},
    }

    # 6. Away-From-Home Private Mesh (Tailscale — Optional)
    ts_installed = bool(cap_probe.get("tailscale_installed", False))
    ts_service = str(cap_probe.get("tailscale_service") or "not_installed")
    ts_backend = str(cap_probe.get("tailscale_backend_state") or "")
    ts_ip = _extract_tailscale_cgnat_ip(list(cap_probe.get("tailscale_ips") or []))
    cfg_host = str(_get_cfg_attr(config, "host", "") or "").strip()
    if not ts_ip and cfg_host:
        ts_ip = _extract_tailscale_cgnat_ip([cfg_host])
        if ts_ip:
            ts_installed = True

    ts_connected = bool(ts_ip) or (
        ts_service == "Running" and ts_backend.lower() == "running"
    )
    ts_auto = ts_connected
    ts_ready = ts_connected
    ts_hidden = "remote_tailscale" in hidden_set
    ts_state = "hidden" if ts_hidden else ("ready" if ts_ready else "needs_setup")

    tailscale_cap: dict[str, Any] = {
        "id": "remote_tailscale",
        "title": CAPABILITY_NAMES["remote_tailscale"],
        "tool_label": "Tailscale",
        "optional": True,
        "state": ts_state,
        "auto_detected": ts_auto,
        "enabled_by_preference": "remote_tailscale" in enabled_set,
        "hidden": ts_hidden,
        "overview": (
            "At home you don't need this. Tailscale is a free app that lets your computer and handheld "
            "reach each other securely from anywhere."
        ),
        "prerequisites": [
            {
                "id": "tailscale_binary",
                "label": "Tailscale installed",
                "ok": ts_installed,
                "optional": True,
                "detail": (
                    "Tailscale is installed."
                    if ts_installed
                    else "Not installed. You don't need it at home."
                ),
            },
            {
                "id": "tailscale_mesh",
                "label": "Signed in and connected",
                "ok": ts_connected,
                "optional": True,
                "detail": (
                    f"Connected. The handheld's address is {ts_ip}."
                    if ts_ip
                    else (
                        "Connected."
                        if ts_connected
                        else "Not signed in."
                    )
                ),
            },
        ],
        "actions": [
            {
                "id": "install_tailscale",
                "label": "Install Tailscale",
                "description": "Installs Tailscale on the handheld.",
                "primary": True,
                "params_schema": [],
            },
            {
                "id": "refresh_tailscale_status",
                "label": "Check Status",
                "description": "Checks whether Tailscale is signed in and connected.",
                "primary": False,
                "params_schema": [],
            },
        ],
        "walkthrough_steps": [
            "Choose Install Tailscale. It installs on the handheld.",
            "Sign in to the same Tailscale account on the handheld and on your computer or phone.",
            "Choose Check Status. When it says Connected, you can use that address away from home.",
        ],
        "details": {
            "tailscale_installed": ts_installed,
            "tailscale_service": ts_service,
            "tailscale_backend_state": ts_backend,
            "tailscale_ip": ts_ip,
            "winget_package_id": VERIFIED_WINGET_PACKAGES["tailscale"],
        },
        "sub_capabilities": {},
    }

    # Whether play time is counted is asked on its own page. Here it can only be hidden.
    playtime_hidden = "playtime" in hidden_set
    playtime_cap: dict[str, Any] = {
        "id": "playtime",
        "title": CAPABILITY_NAMES["playtime"],
        "tool_label": "How long you play which game",
        "optional": True,
        "state": "hidden" if playtime_hidden else "ready",
        "auto_detected": True,
        "enabled_by_preference": "playtime" in enabled_set,
        "hidden": playtime_hidden,
        "overview": "Counts how long you play each game, if you turn it on, and shows it in charts. Hiding the page does not stop the counting.",
        "prerequisites": [],
        "actions": [],
        "walkthrough_steps": [],
        "details": {},
        "sub_capabilities": {},
    }

    ordered = [
        saves_cap,
        playtime_cap,
        mods_cap,
        emulation_cap,
        streaming_cap,
        phone_cap,
        tailscale_cap,
    ]
    cap_map = {item["id"]: item for item in ordered}

    return {
        "ok": True,
        "checked_at": _now_local_iso(),
        "capabilities": cap_map,
        "ordered": ordered,
        "summary": {
            "ready_count": sum(1 for c in ordered if c["state"] == "ready"),
            "needs_setup_count": sum(1 for c in ordered if c["state"] == "needs_setup"),
            "hidden_count": sum(1 for c in ordered if c["state"] == "hidden"),
            "auto_detected_count": sum(1 for c in ordered if c["auto_detected"]),
        },
    }


class NeedsHandheldError(SafetyViolationError):
    """This setup step works only with a handheld connected. Preview Mode answers it with a sample instead."""


def _require_transport(transport: HandheldTransport | None, action_id: str) -> HandheldTransport:
    if transport is None:
        raise NeedsHandheldError("Connect to the handheld first, then try again.")
    return transport


def _run_allowlisted_winget_install(
    transport: HandheldTransport,
    package_key: str,
    *,
    timeout: int = 180,
) -> tuple[bool, str]:
    if package_key not in VERIFIED_WINGET_PACKAGES:
        raise SafetyViolationError(f"Package key {package_key!r} is not in VERIFIED_WINGET_PACKAGES.")
    pkg_id = VERIFIED_WINGET_PACKAGES[package_key]
    ps_script = (
        "$ErrorActionPreference = 'Continue'\n"
        f"winget install --id {pkg_id} -e --source winget "
        "--accept-package-agreements --accept-source-agreements --silent\n"
        "$code = $LASTEXITCODE\n"
        "@{ exit_code = $code } | ConvertTo-Json -Compress\n"
    )
    res = transport.run_powershell(ps_script, timeout=timeout)
    if not res.ok:
        return False, (res.stderr or res.stdout or f"winget exited with status {res.returncode}").strip()
    # A missing winget leaves $LASTEXITCODE null, so only an explicit 0 counts as success.
    exit_code: int | None = None
    lines = [ln.strip() for ln in (res.stdout or "").splitlines() if ln.strip()]
    if lines:
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(lines[-1])
            raw_code = parsed.get("exit_code") if isinstance(parsed, dict) else None
            if isinstance(raw_code, int) and not isinstance(raw_code, bool):
                exit_code = raw_code
    if exit_code is None:
        detail = (res.stderr or res.stdout or "").strip()
        return False, detail or "Windows' own installer (winget) did not answer. On the handheld, open the Microsoft Store, update App Installer, then try again."
    return exit_code == 0, (res.stdout or "").strip()


def _select_ludusavi_win64_asset(release_obj: dict[str, Any]) -> tuple[str, str, str]:
    """Return ``(name, url, sha256)`` for the Windows x64 .zip; refuse a release without a digest."""
    assets = release_obj.get("assets")
    if not isinstance(assets, list):
        raise SafetyViolationError("Ludusavi GitHub release response did not contain an assets list.")

    candidates: list[tuple[int, str, str, str]] = []
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        low = name.lower()
        if not low.endswith(".zip") or not url:
            continue
        if not any(url.startswith(pref) for pref in _ALLOWED_LUDUSAVI_DOWNLOAD_PREFIXES):
            continue
        is_win = "win64" in low or ("windows" in low and ("x86_64" in low or "amd64" in low or "x64" in low))
        if not is_win or "arm64" in low or "win32" in low:
            continue
        priority = 0 if "win64" in low else 1
        candidates.append((priority, name, url, str(asset.get("digest") or "").strip().lower()))

    if not candidates:
        raise SafetyViolationError(
            "Could not find an official Windows x64 .zip asset in the latest mtkennerly/ludusavi release."
        )
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, chosen_name, chosen_url, digest = candidates[0]
    digest_match = re.fullmatch(r"sha256:([0-9a-f]{64})", digest)
    if digest_match is None:
        raise SafetyViolationError(
            "GitHub gives no way to check the Ludusavi download, so it was not used. Install Ludusavi from its own page instead."
        )
    return chosen_name, chosen_url, digest_match.group(1)


def _extract_ludusavi_exe_from_zip_bytes(
    zip_bytes: bytes,
    *,
    max_uncompressed_bytes: int = _DEFAULT_MAX_RELEASE_ZIP_BYTES,
) -> bytes:
    if not zip_bytes:
        raise SafetyViolationError("Downloaded Ludusavi archive was empty.")
    cap = max(1024 * 1024, int(max_uncompressed_bytes))
    try:
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            exe_info: zipfile.ZipInfo | None = None
            total_uncompressed = 0
            for info in zf.infolist():
                if info.is_dir():
                    continue
                safe_member = assert_safe_archive_member(info.filename)
                mode_hi = (info.external_attr >> 16) & 0o170000
                if mode_hi == 0o120000:
                    raise SafetyViolationError("The Ludusavi download was damaged, so it was not installed. Try again.")
                total_uncompressed += max(0, int(info.file_size))
                if total_uncompressed > cap:
                    raise SafetyViolationError("Ludusavi archive exceeded uncompressed size safety cap.")
                if safe_member.rsplit("/", 1)[-1].lower() == "ludusavi.exe":
                    exe_info = info
            if exe_info is None:
                raise SafetyViolationError("Official Ludusavi archive did not contain ludusavi.exe.")
            payload = zf.read(exe_info)
    except zipfile.BadZipFile as exc:
        raise SafetyViolationError("The Ludusavi download was damaged, so it was not installed. Try again.") from exc

    if len(payload) < 2 or len(payload) > cap:
        raise SafetyViolationError("Extracted ludusavi.exe size failed validation.")
    return payload


def _install_ludusavi_with_fallback(
    transport: HandheldTransport,
    *,
    timeout: int = 180,
    urlopen_fn: Any = urllib.request.urlopen,
    max_zip_bytes: int = _DEFAULT_MAX_RELEASE_ZIP_BYTES,
) -> dict[str, Any]:
    winget_ok, _ = _run_allowlisted_winget_install(transport, "ludusavi", timeout=timeout)

    probe_and_init_py = (
        DISCOVER_ENVIRONMENT_REMOTE_SNIPPET
        + "\nimport glob, shutil\n"
        + PROBE_CAPABILITIES_REMOTE_SNIPPET
        + "\ncap = probe_capabilities_state(libs, emu_roots, vols)\n"
        "print(json.dumps(cap))\n"
    )
    post_res = transport.run_python(probe_and_init_py, timeout=min(timeout, 30))
    post_cap: dict[str, Any] = {}
    if post_res.ok and post_res.stdout.strip():
        with contextlib.suppress(json.JSONDecodeError):
            parsed = json.loads(post_res.stdout)
            if isinstance(parsed, dict):
                post_cap = parsed

    if winget_ok and bool(post_cap.get("ludusavi_installed")):
        return {
            "method": "winget",
            "ludusavi_path": str(post_cap.get("ludusavi_path") or ""),
        }

    # Official GitHub Releases HTTPS .zip fallback when winget is unavailable or exits non-zero
    req_meta = urllib.request.Request(
        LUDUSAVI_GITHUB_LATEST_API,
        headers={"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT},
    )
    try:
        with urlopen_fn(req_meta, timeout=min(timeout, 30)) as resp:
            release_raw = resp.read(2 * 1024 * 1024)
    except (OSError, http.client.HTTPException) as exc:
        raise SafetyViolationError(
            "Ludusavi could not be installed, because GitHub did not answer. Check the internet connection, then try again."
        ) from exc

    try:
        release_obj = json.loads(release_raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise SafetyViolationError("GitHub sent an answer this app does not understand, so Ludusavi was not installed. Try again later.") from exc
    if not isinstance(release_obj, dict):
        raise SafetyViolationError("GitHub sent an answer this app does not understand, so Ludusavi was not installed. Try again later.")

    asset_name, download_url, expected_sha256 = _select_ludusavi_win64_asset(release_obj)
    parsed_dl = urllib.parse.urlparse(download_url)
    if parsed_dl.scheme != "https" or not any(
        download_url.startswith(pref) for pref in _ALLOWED_LUDUSAVI_DOWNLOAD_PREFIXES
    ):
        raise SafetyViolationError(f"Blocked untrusted download URL for Ludusavi: {download_url}")

    req_zip = urllib.request.Request(download_url, headers={"User-Agent": USER_AGENT})
    cap_bytes = max(1024 * 1024, int(max_zip_bytes))
    try:
        with urlopen_fn(req_zip, timeout=min(timeout, 90)) as zresp:
            zip_bytes = zresp.read(cap_bytes + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise SafetyViolationError("Ludusavi could not be downloaded. Check the internet connection, then try again.") from exc
    if len(zip_bytes) > cap_bytes:
        raise SafetyViolationError("Ludusavi release archive exceeded maximum download size.")
    if hashlib.sha256(zip_bytes).hexdigest() != expected_sha256:
        raise SafetyViolationError("The Ludusavi download was damaged, so it was not installed. Try again.")

    exe_bytes = _extract_ludusavi_exe_from_zip_bytes(zip_bytes, max_uncompressed_bytes=cap_bytes)

    local_appdata = str(post_cap.get("local_appdata") or "").strip().rstrip("\\/")
    if not local_appdata:
        raise SafetyViolationError("Could not resolve %LOCALAPPDATA% on the handheld for Ludusavi fallback.")
    if local_appdata.startswith("/") and not local_appdata.startswith("//"):
        remote_exe_target = f"{local_appdata}/Programs/Ludusavi/ludusavi.exe"
    else:
        remote_exe_target = assert_safe_windows_target(f"{local_appdata}\\Programs\\Ludusavi\\ludusavi.exe")

    with tempfile.TemporaryDirectory(prefix="ally_ludusavi_") as tmp_d:
        staged_exe = Path(tmp_d) / "ludusavi.exe"
        staged_exe.write_bytes(exe_bytes)
        up_res = transport.upload_file(staged_exe, remote_exe_target)
        if not up_res.get("ok"):
            raise SafetyViolationError("Failed transferring extracted ludusavi.exe to handheld.")

    verify_res = transport.run_python(probe_and_init_py, timeout=min(timeout, 30))
    verified_cap: dict[str, Any] = {}
    if verify_res.ok and verify_res.stdout.strip():
        with contextlib.suppress(json.JSONDecodeError):
            parsed_v = json.loads(verify_res.stdout)
            if isinstance(parsed_v, dict):
                verified_cap = parsed_v

    if not verified_cap.get("ludusavi_installed") and not os.path.isfile(remote_exe_target):
        raise SafetyViolationError("Ludusavi was copied to the handheld but could not be found there afterwards. Try again.")

    return {
        "method": "github_release_zip",
        "asset_name": asset_name,
        "ludusavi_path": str(verified_cap.get("ludusavi_path") or remote_exe_target),
    }


_MACOS_NXM_HANDLER_APP = "Ally Companion NXM Handler.app"
_MACOS_NXM_BUNDLE_ID = "org.opensource.ally-companion.nxm"


def _applescript_string_literal(val: str) -> str:
    escaped = val.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _open_nxm_links_with(bundle_id: str) -> bool:
    """Make one app open nxm:// links for this Mac user, and return whether macOS now says it does.

    Several installed apps can offer to open these links, and macOS then picks one by itself.
    """
    utf8 = 0x08000100
    try:
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        ls = ctypes.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringGetCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        ls.LSSetDefaultHandlerForURLScheme.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        ls.LSCopyDefaultHandlerForURLScheme.argtypes = [ctypes.c_void_p]
        ls.LSCopyDefaultHandlerForURLScheme.restype = ctypes.c_void_p
        scheme = cf.CFStringCreateWithCString(None, b"nxm", utf8)
        ls.LSSetDefaultHandlerForURLScheme(scheme, cf.CFStringCreateWithCString(None, bundle_id.encode(), utf8))
        chosen = ls.LSCopyDefaultHandlerForURLScheme(scheme)
        text = ctypes.create_string_buffer(512)
        if not chosen or not cf.CFStringGetCString(chosen, text, len(text), utf8):
            return False
        return text.value.decode("utf-8", "replace").lower() == bundle_id.lower()
    except (OSError, AttributeError):
        return False


def _register_or_unregister_macos_nxm_droplet(
    config: Any,
    *,
    unregister: bool,
    macos_apps_dir_override: str = "",
) -> dict[str, Any]:
    """Create or remove a native macOS AppleScript URL handler droplet for nxm:// links."""
    raw_override = (macos_apps_dir_override or "").strip()
    if raw_override:
        if "\x00" in raw_override or ".." in Path(raw_override).parts:
            raise SafetyViolationError(f"Invalid macos_apps_dir path: {raw_override!r}")
        apps_dir = Path(raw_override).expanduser().resolve()
        use_launch_services = False
    else:
        explicit_cfg_dir = _get_cfg_attr(config, "config_directory", None) or os.environ.get(
            "ALLY_COMPANION_CONFIG_DIR", ""
        ).strip()
        if explicit_cfg_dir:
            apps_dir = Path(str(explicit_cfg_dir)).expanduser().resolve() / "Applications"
            use_launch_services = False
        else:
            apps_dir = (Path.home() / "Applications").resolve()
            use_launch_services = True

    app_path = apps_dir / _MACOS_NXM_HANDLER_APP
    if unregister:
        if use_launch_services and app_path.exists() and LSREGISTER_BIN.is_file():
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                subprocess.run(
                    [str(LSREGISTER_BIN), "-u", str(app_path)],
                    capture_output=True,
                    text=True,
                    timeout=15,
                    check=False,
                )
        removed = False
        if app_path.is_symlink():
            app_path.unlink(missing_ok=True)
            removed = True
        elif app_path.exists():
            shutil.rmtree(app_path)
            removed = True
        return {
            "ok": True,
            "registered": False,
            "removed": removed,
            "app_path": str(app_path),
            "launch_services_invoked": use_launch_services,
        }

    osacompile_bin = Path("/usr/bin/osacompile")
    if not osacompile_bin.is_file():
        raise SafetyViolationError("/usr/bin/osacompile is required on macOS to register the nxm:// handler.")

    local_main = str(Path(__file__).resolve().parents[1] / "__main__.py")
    local_src = str(Path(__file__).resolve().parents[2])
    local_py = sys.executable or shutil.which("python3") or "/usr/bin/python3"
    for label, candidate in (
        ("python executable", local_py),
        ("__main__.py", local_main),
        ("src root", local_src),
    ):
        if any(ch in candidate for ch in ("\x00", "\r", "\n")):
            raise SafetyViolationError(f"Unsupported control character in {label} path.")

    apps_dir.mkdir(parents=True, exist_ok=True)
    if app_path.is_symlink():
        app_path.unlink(missing_ok=True)
    elif app_path.exists():
        shutil.rmtree(app_path)

    shell_prefix = (
        f"PYTHONDONTWRITEBYTECODE=1 PYTHONPATH={shlex.quote(local_src)} "
        f"{shlex.quote(local_py)} {shlex.quote(local_main)} nxm --show "
    )
    quoted_prefix = _applescript_string_literal(shell_prefix)
    applescript_src = (
        "on open location this_URL\n"
        f'    do shell script {quoted_prefix} & (quoted form of this_URL) & " >/dev/null 2>&1"\n'
        "end open location\n"
    )
    compile_res = subprocess.run(
        [str(osacompile_bin), "-o", str(app_path), "-e", applescript_src],
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    plist_path = app_path / "Contents" / "Info.plist"
    if compile_res.returncode != 0 or not plist_path.is_file():
        err_detail = (compile_res.stderr or compile_res.stdout or "osacompile failed").strip()
        raise SafetyViolationError(f"Could not compile macOS nxm:// protocol handler: {err_detail}")

    plist_data = plistlib.loads(plist_path.read_bytes())
    plist_data["CFBundleIdentifier"] = _MACOS_NXM_BUNDLE_ID
    plist_data["CFBundleName"] = "Ally Companion NXM Handler"
    plist_data["CFBundleDisplayName"] = "Ally Companion NXM Handler"
    plist_data["LSBackgroundOnly"] = True
    plist_data["CFBundleURLTypes"] = [
        {
            "CFBundleURLName": "Nexus Mod Manager URL",
            "CFBundleURLSchemes": ["nxm"],
        }
    ]
    plist_path.write_bytes(plistlib.dumps(plist_data, sort_keys=True))

    codesign_bin = Path("/usr/bin/codesign")
    if codesign_bin.is_file():
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            subprocess.run(
                [str(codesign_bin), "--force", "--deep", "--sign", "-", str(app_path)],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )

    ls_ok = False
    if use_launch_services and LSREGISTER_BIN.is_file():
        with contextlib.suppress(OSError, subprocess.TimeoutExpired):
            ls_proc = subprocess.run(
                [str(LSREGISTER_BIN), "-f", str(app_path)],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            ls_ok = ls_proc.returncode == 0

    if use_launch_services and not _open_nxm_links_with(_MACOS_NXM_BUNDLE_ID):
        raise SafetyViolationError(
            "Another app on this Mac still opens Mod Manager Download links, so they will not come here."
            " You can still choose Manual Download on Nexus Mods and then Add Mod."
        )

    return {
        "ok": True,
        "registered": True,
        "app_path": str(app_path),
        "plist_path": str(plist_path),
        "launch_services_invoked": ls_ok,
    }


def _nxm_registry_script(*, unregister: bool, command: str = "") -> str:
    """Return the PowerShell that turns nxm:// links on or off for one Windows user.

    ``command`` is the exact program to run. Without it, the script looks for the app on the computer it runs on.
    """
    if unregister:
        return (
            "$ErrorActionPreference = 'Continue'\n"
            "$nxmRoot = 'HKCU:\\Software\\Classes\\nxm'\n"
            "$nxmCmdKey = 'HKCU:\\Software\\Classes\\nxm\\shell\\open\\command'\n"
            "$restored = $false\n"
            "if (Test-Path $nxmRoot) {\n"
            "    $props = Get-ItemProperty -Path $nxmRoot -ErrorAction SilentlyContinue\n"
            "    $prevCmd = if ($props -and $props.PSObject.Properties['AllyCompanionPrevCommand']) { [string]$props.AllyCompanionPrevCommand } else { '' }\n"
            "    $prevDesc = if ($props -and $props.PSObject.Properties['AllyCompanionPrevDescription']) { [string]$props.AllyCompanionPrevDescription } else { 'URL:Nexus Mod Protocol' }\n"
            "    $curCmd = if (Test-Path $nxmCmdKey) { [string](Get-ItemProperty -Path $nxmCmdKey -ErrorAction SilentlyContinue).'(default)' } else { '' }\n"
            "    if ($curCmd -and ($curCmd -notmatch 'ally[-_ ]?companion')) {\n"
            "        # Another app has taken over since; only remove our own markers.\n"
            "        foreach ($propName in @('AllyCompanionPrevCommand', 'AllyCompanionPrevDescription', 'AllyCompanionManaged')) {\n"
            "            Remove-ItemProperty -Path $nxmRoot -Name $propName -ErrorAction SilentlyContinue\n"
            "        }\n"
            "    } elseif ($prevCmd) {\n"
            "        if (-not (Test-Path $nxmCmdKey)) { New-Item -Path $nxmCmdKey -Force | Out-Null }\n"
            "        Set-ItemProperty -Path $nxmCmdKey -Name '(Default)' -Value $prevCmd\n"
            "        Set-ItemProperty -Path $nxmRoot -Name '(Default)' -Value $prevDesc\n"
            "        foreach ($propName in @('AllyCompanionPrevCommand', 'AllyCompanionPrevDescription', 'AllyCompanionManaged')) {\n"
            "            Remove-ItemProperty -Path $nxmRoot -Name $propName -ErrorAction SilentlyContinue\n"
            "        }\n"
            "        $restored = $true\n"
            "    } else {\n"
            "        Remove-Item -Path $nxmRoot -Recurse -Force\n"
            "    }\n"
            "}\n"
            "@{ ok = $true; registered = $false; restored_previous = $restored } | ConvertTo-Json -Compress\n"
        )
    find_command = (
        "$cliCmd = Get-Command ally-companion -ErrorAction SilentlyContinue\n"
        "$appExe = Join-Path $env:LOCALAPPDATA 'AllyCompanion\\app\\ally-companion.exe'\n"
        "$appMain = Join-Path $env:LOCALAPPDATA 'AllyCompanion\\app\\src\\ally_companion\\__main__.py'\n"
        # Ally-Companion-Setup.exe installs for everyone or for one user.
        "$setupExe = @($env:ProgramFiles, (Join-Path $env:LOCALAPPDATA 'Programs')) | Where-Object { $_ } |\n"
        "    ForEach-Object { Join-Path $_ 'Ally Companion\\AllyCompanion.exe' } | Where-Object { Test-Path $_ } | Select-Object -First 1\n"
        "$handler = ''\n"
        "if ($cliCmd -and $cliCmd.Source) {\n"
        "    $handler = '\"' + $cliCmd.Source + '\" nxm \"%1\"'\n"
        "} elseif ($env:LOCALAPPDATA -and (Test-Path $appExe)) {\n"
        "    $handler = '\"' + $appExe + '\" nxm \"%1\"'\n"
        "} elseif ($setupExe) {\n"
        "    $handler = '\"' + $setupExe + '\" nxm \"%1\"'\n"
        "} else {\n"
        "    $realPy = ''\n"
        "    $cands = @()\n"
        "    $gpy = Get-Command python.exe -ErrorAction SilentlyContinue\n"
        "    if ($gpy -and $gpy.Source) { $cands += $gpy.Source }\n"
        "    if ($env:LOCALAPPDATA) {\n"
        "        $cands += @(Get-ChildItem -Path (Join-Path $env:LOCALAPPDATA 'Programs\\Python\\Python3*\\python.exe') -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName })\n"
        "    }\n"
        "    if ($env:ProgramFiles) {\n"
        "        $cands += @(Get-ChildItem -Path (Join-Path $env:ProgramFiles 'Python3*\\python.exe') -ErrorAction SilentlyContinue | Sort-Object FullName -Descending | ForEach-Object { $_.FullName })\n"
        "    }\n"
        "    foreach ($cp in $cands) {\n"
        "        if ($cp -and ($cp -notmatch 'WindowsApps') -and (Test-Path $cp) -and ((Get-Item $cp).Length -gt 0)) {\n"
        "            $realPy = $cp; break\n"
        "        }\n"
        "    }\n"
        "    if ($realPy -and $env:LOCALAPPDATA -and (Test-Path $appMain)) {\n"
        "        $handler = '\"' + $realPy + '\" \"' + $appMain + '\" nxm \"%1\"'\n"
        "    } elseif ($realPy) {\n"
        "        $handler = '\"' + $realPy + '\" -m ally_companion nxm \"%1\"'\n"
        "    } else {\n"
        "        $pyLauncher = Get-Command py.exe -ErrorAction SilentlyContinue\n"
        "        if (-not $pyLauncher -or -not $pyLauncher.Source) {\n"
        "            throw 'Python 3.10+ or ally-companion executable is required before registering the nxm:// protocol handler.'\n"
        "        }\n"
        "        if ($env:LOCALAPPDATA -and (Test-Path $appMain)) {\n"
        "            $handler = '\"' + $pyLauncher.Source + '\" -3 \"' + $appMain + '\" nxm \"%1\"'\n"
        "        } else {\n"
        "            $handler = '\"' + $pyLauncher.Source + '\" -3 -m ally_companion nxm \"%1\"'\n"
        "        }\n"
        "    }\n"
        "}\n"
    )
    if command:
        quoted = command.replace("'", "''")
        find_command = f"$handler = '{quoted}'\n"
    return (
        "$ErrorActionPreference = 'Stop'\n"
        + find_command
        + "$nxmRoot = 'HKCU:\\Software\\Classes\\nxm'\n"
        "$nxmCmdKey = 'HKCU:\\Software\\Classes\\nxm\\shell\\open\\command'\n"
        "$prevCmd = ''\n"
        "$prevDesc = ''\n"
        "if (Test-Path $nxmCmdKey) {\n"
        "    try { $prevCmd = [string](Get-ItemProperty -Path $nxmCmdKey -ErrorAction SilentlyContinue).'(default)' } catch { $prevCmd = '' }\n"
        "}\n"
        "if (Test-Path $nxmRoot) {\n"
        "    try { $prevDesc = [string](Get-ItemProperty -Path $nxmRoot -ErrorAction SilentlyContinue).'(default)' } catch { $prevDesc = '' }\n"
        "}\n"
        # New-Item -Force would delete an existing key with every value and subkey under it.
        "if (-not (Test-Path $nxmRoot)) { New-Item -Path $nxmRoot -Force | Out-Null }\n"
        "if ($prevCmd -and ($prevCmd -notmatch 'ally[-_ ]?companion')) {\n"
        "    New-ItemProperty -Path $nxmRoot -Name 'AllyCompanionPrevCommand' -Value $prevCmd -PropertyType String -Force | Out-Null\n"
        "    if ($prevDesc) {\n"
        "        New-ItemProperty -Path $nxmRoot -Name 'AllyCompanionPrevDescription' -Value $prevDesc -PropertyType String -Force | Out-Null\n"
        "    }\n"
        "}\n"
        "New-ItemProperty -Path $nxmRoot -Name 'AllyCompanionManaged' -Value '1' -PropertyType String -Force | Out-Null\n"
        "Set-ItemProperty -Path $nxmRoot -Name '(Default)' -Value 'URL:Nexus Mod Protocol'\n"
        "New-ItemProperty -Path $nxmRoot -Name 'URL Protocol' -Value '' -PropertyType String -Force | Out-Null\n"
        "if (-not (Test-Path $nxmCmdKey)) { New-Item -Path $nxmCmdKey -Force | Out-Null }\n"
        "Set-ItemProperty -Path $nxmCmdKey -Name '(Default)' -Value $handler\n"
        "@{ ok = $true; registered = $true; handler = $handler } | ConvertTo-Json -Compress\n"
    )


def _nxm_command() -> str:
    """Return the command Windows runs for a link when this copy of the app is the one to open."""
    return " ".join(f'"{part}"' for part in own_command()) + ' nxm --show "%1"'


def _this_windows_pc() -> HandheldTransport | None:
    return LocalWindowsTransport() if os.name == "nt" else None


def _run_nxm_registry_script(
    transport: HandheldTransport, *, unregister: bool, command: str, timeout: int
) -> bool:
    """Turn links on or off on one Windows computer. Return whether an earlier app got them back."""
    res = transport.run_powershell(_nxm_registry_script(unregister=unregister, command=command), timeout=min(timeout, 25))
    if not res.ok:
        raise SafetyViolationError((res.stderr or "Windows did not accept the change.").strip())
    with contextlib.suppress(json.JSONDecodeError):
        out = json.loads(res.stdout or "{}")
        return isinstance(out, dict) and bool(out.get("restored_previous", False))
    return False


def _update_feature_set_on_config(config: Any, field_name: str, cap_id: str, *, add: bool) -> list[str]:
    current = _normalize_feature_id_set(_get_cfg_attr(config, field_name, None))
    if add:
        current.add(cap_id)
    else:
        current.discard(cap_id)
    ordered = [cid for cid in CAPABILITY_IDS if cid in current]
    _set_cfg_attr(config, field_name, ordered)
    return ordered


def run_capability_setup_action(
    transport: HandheldTransport | None,
    config: Any,
    *,
    capability_id: str,
    action_id: str,
    params: dict[str, Any] | None = None,
    timeout: int = 180,
    urlopen_fn: Any = urllib.request.urlopen,
    tls_dir_override: Path | None = None,
    devices_path_override: Path | None = None,
) -> dict[str, Any]:
    """Execute a strictly allowlisted setup or visibility action for an optional capability.

    Never executes arbitrary shell commands or caller-supplied package identifiers.
    """
    clean_cap = (capability_id or "").strip().lower()
    clean_act = (action_id or "").strip().lower()

    if clean_cap not in ALLOWED_CAPABILITY_ACTIONS:
        raise SafetyViolationError(
            f"Unsupported capability_id {capability_id!r}. Allowed: {', '.join(CAPABILITY_IDS)}."
        )
    if clean_act not in ALLOWED_CAPABILITY_ACTIONS[clean_cap]:
        allowed_list = ", ".join(ALLOWED_CAPABILITY_ACTIONS[clean_cap])
        raise SafetyViolationError(
            f"Action {action_id!r} is not allowlisted for capability '{clean_cap}' (allowed: {allowed_list})."
        )

    if params is not None and not isinstance(params, dict):
        raise SafetyViolationError("Action params must be a dictionary when provided.")
    clean_params = dict(params or {})
    allowed_param_keys = _ALLOWED_ACTION_PARAMS.get((clean_cap, clean_act), frozenset())
    unexpected_keys = sorted(set(clean_params.keys()) - set(allowed_param_keys))
    if unexpected_keys:
        raise SafetyViolationError(
            f"Rejected unexpected parameter(s) for {clean_cap}.{clean_act}: {', '.join(unexpected_keys)}."
        )

    message = ""
    next_step = ""
    snapshot_override: dict[str, Any] | None = None
    sunshine_probe_result: dict[str, Any] | None = None

    if clean_act == "hide_capability":
        _update_feature_set_on_config(config, "hidden_features", clean_cap, add=True)
        message = f"{CAPABILITY_NAMES[clean_cap]} is hidden."
        next_step = "To bring it back, open Health & Settings and look under Tabs & Features."

    elif clean_act == "show_capability":
        _update_feature_set_on_config(config, "hidden_features", clean_cap, add=False)
        message = f"{CAPABILITY_NAMES[clean_cap]} is shown again."
        next_step = ""

    elif clean_cap == "saves" and clean_act == "install_ludusavi":
        active_tp = _require_transport(transport, clean_act)
        _install_ludusavi_with_fallback(
            active_tp,
            timeout=timeout,
            urlopen_fn=urlopen_fn,
        )
        _update_feature_set_on_config(config, "enabled_features", "saves", add=True)
        _update_feature_set_on_config(config, "hidden_features", "saves", add=False)
        message = "Save backups are set up."
        next_step = "Now open Saves and choose Find My Saves."

    elif clean_cap == "mods" and clean_act == "enable_mods_workspace":
        _update_feature_set_on_config(config, "enabled_features", "mods", add=True)
        _update_feature_set_on_config(config, "hidden_features", "mods", add=False)
        message = "Mods are turned on."
        next_step = "Pick a game from the list to see its mods."

    elif clean_cap == "mods" and clean_act == "locate_custom_game_dir":
        raw_name = str(clean_params.get("name") or "").strip()
        raw_dir = str(clean_params.get("install_dir") or "").strip()
        raw_adapter = str(clean_params.get("adapter") or "generic").strip().lower() or "generic"
        raw_adapter = MOD_ADAPTER_ALIASES.get(raw_adapter, raw_adapter)
        if not raw_name or "\x00" in raw_name:
            raise SafetyViolationError("Custom game name cannot be empty.")
        if raw_adapter not in VALID_MOD_ADAPTERS:
            raise SafetyViolationError(
                f"Unsupported mod adapter {raw_adapter!r}. Allowed: {', '.join(sorted(VALID_MOD_ADAPTERS))}."
            )
        safe_dir = assert_safe_windows_target(raw_dir)
        if is_anti_cheat_protected(raw_name, safe_dir):
            raise SafetyViolationError(
                f"'{raw_name}' uses online anti-cheat protection and is kept locked for account safety."
            )
        if transport is not None:
            ac_py = (
                f"{ANTI_CHEAT_SCAN_REMOTE_PY}\n"
                "import json\n"
                f"root = {json.dumps(safe_dir)}\n"
                "def _is_reparse(p):\n"
                "    try:\n"
                "        if os.path.islink(p):\n"
                "            return True\n"
                "        return bool(getattr(os.lstat(p), 'st_file_attributes', 0) & 0x400)\n"
                "    except OSError:\n"
                "        return False\n"
                "def _has_reparse_ancestor(p):\n"
                "    if os.path.lexists(p) and _is_reparse(p):\n"
                "        return True\n"
                "    posix_sys_roots = {'/', '/var', '/tmp', '/private', '/private/var', '/private/tmp'}\n"
                "    cur = os.path.abspath(p)\n"
                "    while cur:\n"
                "        if os.name != 'nt' and cur in posix_sys_roots:\n"
                "            break\n"
                "        if os.path.lexists(cur) and _is_reparse(cur):\n"
                "            return True\n"
                "        parent = os.path.dirname(cur)\n"
                "        if parent == cur:\n"
                "            break\n"
                "        cur = parent\n"
                "    return False\n"
                "is_rep = _has_reparse_ancestor(root)\n"
                "exists = os.path.isdir(root) and not is_rep\n"
                "has_ac = exists and anti_cheat_in(root)\n"
                "print(json.dumps({'exists': exists, 'is_reparse': is_rep, 'has_ac': has_ac}))\n"
            )
            ac_res = transport.run_python(ac_py, timeout=min(timeout, 20))
            if not ac_res.ok or not ac_res.stdout.strip():
                raise SafetyViolationError(
                    (ac_res.stderr or f"Could not verify custom game folder at {safe_dir}.").strip()
                )
            try:
                ac_info = json.loads(ac_res.stdout)
            except json.JSONDecodeError as exc:
                raise SafetyViolationError(f"The handheld could not check {safe_dir}. Try again.") from exc
            if not isinstance(ac_info, dict):
                raise SafetyViolationError(f"The handheld could not check {safe_dir}. Try again.")
            if ac_info.get("is_reparse"):
                raise SafetyViolationError(f"{safe_dir} is a link to another folder. Choose the game's real folder.")
            if ac_info.get("has_ac"):
                raise SafetyViolationError(
                    f"Anti-cheat protection was found in {safe_dir}. Ally Companion does not change it, because mods could get your account banned."
                )

        if hasattr(config, "add_custom_mod_target") and callable(config.add_custom_mod_target):
            entry = config.add_custom_mod_target(raw_name, safe_dir, adapter=raw_adapter)
        else:
            slug = re.sub(r"[^a-z0-9]+", "-", raw_name.lower()).strip("-")[:48] or "game"
            entry = {"id": f"custom:{slug}", "name": raw_name, "install_dir": safe_dir, "adapter": raw_adapter}
            cur_list = list(_get_cfg_attr(config, "custom_mod_targets", []) or [])
            cur_list = [t for t in cur_list if isinstance(t, dict) and t.get("id") != entry["id"]]
            cur_list.append(entry)
            _set_cfg_attr(config, "custom_mod_targets", cur_list)

        _update_feature_set_on_config(config, "enabled_features", "mods", add=True)
        _update_feature_set_on_config(config, "hidden_features", "mods", add=False)
        message = f"Added {entry['name']} ({entry['install_dir']})."
        next_step = "It is now in the list on the Mods page."

    elif clean_cap == "mods" and clean_act == "register_nxm_bridge":
        unregister = bool(clean_params.get("unregister", False))
        raw_macos_apps_dir = str(clean_params.get("macos_apps_dir") or "").strip()
        is_macos_host = sys.platform == "darwin"
        # Links belong on the computer the person is using. A paired handheld is set up too when it answers.
        paired = transport is None or isinstance(transport, SshTransport)
        this_pc = _this_windows_pc() if paired else None
        here = "this Mac" if is_macos_host else "this PC" if this_pc is not None else ""
        if is_macos_host:
            _register_or_unregister_macos_nxm_droplet(
                config,
                unregister=unregister,
                macos_apps_dir_override=raw_macos_apps_dir,
            )
        if this_pc is not None:
            _run_nxm_registry_script(this_pc, unregister=unregister, command=_nxm_command(), timeout=timeout)

        restored_prev = False
        on_handheld = False
        if transport is not None or not here:
            handheld = _require_transport(transport, clean_act)
            is_same_computer = getattr(handheld, "mode_name", "") == "local_handheld"
            try:
                restored_prev = _run_nxm_registry_script(
                    handheld, unregister=unregister, command=_nxm_command() if is_same_computer else "", timeout=timeout
                )
                on_handheld = True
            except SafetyViolationError:
                if not here:
                    raise
        _set_cfg_attr(config, "nxm_handler_registered", not unregister)
        places = " and ".join(p for p in (here, "the handheld" if on_handheld else "") if p)
        if unregister:
            message = f"Mod Manager Download links are off on {places}."
            if restored_prev:
                message += " Restored previous app for them on the handheld."
        else:
            message = f"Mod Manager Download links now open in Ally Companion on {places}."
        next_step = (
            "You can still choose Manual Download on Nexus Mods and then Add Mod."
            if unregister
            else "Choose Mod Manager Download on Nexus Mods. The mod then waits for you on the Mods page."
        )

    elif clean_cap == "emulation" and clean_act == "install_retroarch":
        active_tp = _require_transport(transport, clean_act)
        ok_wg, detail_wg = _run_allowlisted_winget_install(active_tp, "retroarch", timeout=timeout)
        if not ok_wg:
            raise SafetyViolationError(f"RetroArch could not be installed: {detail_wg}")
        _update_feature_set_on_config(config, "enabled_features", "emulation", add=True)
        _update_feature_set_on_config(config, "hidden_features", "emulation", add=False)
        message = "RetroArch is installed."
        next_step = "Open RetroArch on the handheld, then Online Updater, then Core Downloader, and add your consoles."

    elif clean_cap == "emulation" and clean_act == "set_custom_emulation_root":
        raw_path = str(clean_params.get("path") or "").strip()
        create_dirs = bool(clean_params.get("create_dirs", True))
        safe_emu_path = assert_safe_windows_target(raw_path)
        if transport is not None:
            init_emu_py = (
                "import json, os\n"
                f"root = {json.dumps(safe_emu_path)}\n"
                f"create_dirs = {bool(create_dirs)!r}\n"
                "def _is_reparse(p):\n"
                "    try:\n"
                "        if os.path.islink(p):\n"
                "            return True\n"
                "        return bool(getattr(os.lstat(p), 'st_file_attributes', 0) & 0x400)\n"
                "    except OSError:\n"
                "        return False\n"
                "def _has_reparse_ancestor(p):\n"
                "    if os.path.lexists(p) and _is_reparse(p):\n"
                "        return True\n"
                "    posix_sys_roots = {'/', '/var', '/tmp', '/private', '/private/var', '/private/tmp'}\n"
                "    cur = os.path.abspath(p)\n"
                "    while cur:\n"
                "        if os.name != 'nt' and cur in posix_sys_roots:\n"
                "            break\n"
                "        if os.path.lexists(cur) and _is_reparse(cur):\n"
                "            return True\n"
                "        parent = os.path.dirname(cur)\n"
                "        if parent == cur:\n"
                "            break\n"
                "        cur = parent\n"
                "    return False\n"
                "try:\n"
                "    if _has_reparse_ancestor(root):\n"
                "        print(json.dumps({'ok': False, 'error': 'Symlink or junction emulation root is not allowed.'}))\n"
                "    elif os.path.exists(root) and not os.path.isdir(root):\n"
                "        print(json.dumps({'ok': False, 'error': f'Emulation root exists and is not a directory: {root}'}))\n"
                "    elif create_dirs:\n"
                "        roms_p = os.path.join(root, 'roms')\n"
                "        saves_p = os.path.join(root, 'saves')\n"
                "        os.makedirs(roms_p, exist_ok=True)\n"
                "        os.makedirs(saves_p, exist_ok=True)\n"
                "        if _is_reparse(roms_p) or _is_reparse(saves_p) or not os.path.isdir(root):\n"
                "            print(json.dumps({'ok': False, 'error': 'Symlink or invalid subfolder detected in emulation root.'}))\n"
                "        else:\n"
                "            print(json.dumps({'ok': True}))\n"
                "    else:\n"
                "        if not os.path.isdir(root):\n"
                "            print(json.dumps({'ok': False, 'error': f'Emulation folder was not found on the handheld: {root}'}))\n"
                "        else:\n"
                "            print(json.dumps({'ok': True}))\n"
                "except OSError as exc:\n"
                "    print(json.dumps({'ok': False, 'error': f'Could not configure emulation folder at {root}: {exc}'}))\n"
            )
            emu_res = transport.run_python(init_emu_py, timeout=min(timeout, 25))
            if not emu_res.ok or not emu_res.stdout.strip():
                raise SafetyViolationError(
                    (emu_res.stderr or f"Could not verify emulation folder at {safe_emu_path}.").strip()
                )
            try:
                parsed_emu = json.loads(emu_res.stdout)
            except json.JSONDecodeError as exc:
                raise SafetyViolationError(f"Invalid emulation folder check response for {safe_emu_path}.") from exc
            if not isinstance(parsed_emu, dict) or not parsed_emu.get("ok", False):
                raise SafetyViolationError(
                    str((parsed_emu.get("error") if isinstance(parsed_emu, dict) else "") or "Invalid emulation root.")
                )
            with contextlib.suppress(AttributeError, TypeError):
                transport._ally_custom_emulation_root = safe_emu_path  # type: ignore[attr-defined]
        _set_cfg_attr(config, "custom_emulation_root", safe_emu_path)
        _update_feature_set_on_config(config, "enabled_features", "emulation", add=True)
        _update_feature_set_on_config(config, "hidden_features", "emulation", add=False)
        message = f"Your emulation folder is now {safe_emu_path}."
        next_step = "Choose Add Games to copy games from this computer."

    elif clean_cap == "emulation" and clean_act == "emudeck_installer_guide":
        message = (
            "On the handheld, download EmuDeck for Windows from https://www.emudeck.com and run it. "
            "When it asks where to keep games, choose your memory card if you have one."
        )
        next_step = "When it is done, come back to Emulation and choose I've Installed EmuDeck."

    elif clean_cap == "streaming" and clean_act == "install_moonlight":
        active_tp = _require_transport(transport, clean_act)
        ok_ml, detail_ml = _run_allowlisted_winget_install(active_tp, "moonlight", timeout=timeout)
        if not ok_ml:
            raise SafetyViolationError(f"Moonlight could not be installed: {detail_ml}")
        _update_feature_set_on_config(config, "enabled_features", "streaming", add=True)
        _update_feature_set_on_config(config, "hidden_features", "streaming", add=False)
        message = "Moonlight is installed."
        next_step = "Start Sunshine on your gaming PC. Then open Moonlight on the handheld and pair them."

    elif clean_cap == "streaming" and clean_act == "install_chiaki":
        active_tp = _require_transport(transport, clean_act)
        ok_ck, detail_ck = _run_allowlisted_winget_install(active_tp, "chiaki_ng", timeout=timeout)
        if not ok_ck:
            raise SafetyViolationError(f"chiaki-ng could not be installed: {detail_ck}")
        _update_feature_set_on_config(config, "enabled_features", "streaming", add=True)
        _update_feature_set_on_config(config, "hidden_features", "streaming", add=False)
        message = "chiaki-ng is installed."
        next_step = "Turn on your PlayStation, then open chiaki-ng on the handheld to add it."

    elif clean_cap == "streaming" and clean_act == "probe_sunshine_host":
        raw_host = str(clean_params.get("host") or _get_cfg_attr(config, "pc_streaming_host", "") or "").strip()
        if not raw_host:
            raise SafetyViolationError("Provide a Sunshine host IP or hostname to probe.")
        clean_host = sanitize_ssh_field(raw_host, "PC streaming host", allow_empty=False)
        _set_cfg_attr(config, "pc_streaming_host", clean_host)
        probe_out = _probe_sunshine_tcp(transport, clean_host, timeout=min(timeout, 15))
        sunshine_probe_result = probe_out
        if transport is None:
            snapshot_override = {"capabilities_probe": {"sunshine_preflight": probe_out}}
        if probe_out["reachable"]:
            message = f"The handheld can reach Sunshine on {clean_host}."
            next_step = "Open Moonlight on the handheld to start playing."
        else:
            message = f"Sunshine did not answer on {clean_host}."
            next_step = "Check that the PC is on, Sunshine is running, and Windows allows it on private networks."

    elif clean_cap == "phone_companion" and clean_act == "enable_phone_companion":
        raw_extra = clean_params.get("extra_hosts")
        extra_hosts: list[str] = []
        if raw_extra is not None:
            if not isinstance(raw_extra, list):
                raise SafetyViolationError("extra_hosts must be a list of IP or hostname strings.")
            for item in raw_extra:
                extra_hosts.append(sanitize_ssh_field(str(item or ""), "TLS SAN host", allow_empty=False))

        explicit_cfg_dir = _get_cfg_attr(config, "config_directory", None)
        tls_dir = (
            Path(tls_dir_override)
            if tls_dir_override is not None
            else ((Path(explicit_cfg_dir) if explicit_cfg_dir else config_dir()) / "tls")
        )
        try:
            from ally_companion.api.tls import ensure_tls_identity

            ensure_tls_identity(tls_dir=tls_dir, extra_hosts=extra_hosts)
        except ModuleNotFoundError as exc:
            raise SafetyViolationError(pairing_part_missing()) from exc

        _set_cfg_attr(config, "mobile_enabled", True)
        _update_feature_set_on_config(config, "enabled_features", "phone_companion", add=False)
        _update_feature_set_on_config(config, "hidden_features", "phone_companion", add=False)
        message = "Phone pairing is on."
        next_step = "Scan the code with the Ally Companion app on your phone."

    elif clean_cap == "phone_companion" and clean_act == "disable_phone_companion":
        _set_cfg_attr(config, "mobile_enabled", False)
        _update_feature_set_on_config(config, "enabled_features", "phone_companion", add=False)
        message = "Phone pairing is off. No phone can connect."
        next_step = "Phones you paired can connect again if you turn it back on."

    elif clean_cap == "remote_tailscale" and clean_act == "install_tailscale":
        active_tp = _require_transport(transport, clean_act)
        ok_ts, detail_ts = _run_allowlisted_winget_install(active_tp, "tailscale", timeout=timeout)
        if not ok_ts:
            raise SafetyViolationError(f"Tailscale could not be installed: {detail_ts}")
        _update_feature_set_on_config(config, "enabled_features", "remote_tailscale", add=True)
        _update_feature_set_on_config(config, "hidden_features", "remote_tailscale", add=False)
        message = "Tailscale is installed."
        next_step = "Sign in to Tailscale on the handheld, then choose Check Status."

    elif clean_cap == "remote_tailscale" and clean_act == "refresh_tailscale_status":
        _ = _require_transport(transport, clean_act)
        message = "Checked Tailscale."
        next_step = "If it is not connected, open Tailscale on the handheld and sign in."

    updated = inspect_capabilities(
        transport,
        config,
        snapshot=snapshot_override,
        timeout=min(timeout, 30),
        tls_dir_override=tls_dir_override,
        devices_path_override=devices_path_override,
    )
    updated_cap = dict(updated["capabilities"][clean_cap])
    if sunshine_probe_result is not None and snapshot_override is None:
        updated_cap["details"] = {
            **dict(updated_cap.get("details") or {}),
            "sunshine_preflight": sunshine_probe_result,
        }

    return {
        "ok": True,
        "capability_id": clean_cap,
        "action_id": clean_act,
        "message": message,
        "next_step": next_step,
        "updated_capability": updated_cap,
    }
