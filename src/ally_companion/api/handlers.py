"""Versioned /api/v1/* HTTP request router shared by Mode A (handheld) and Mode B (bridge)."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import queue
import re
import shutil
import ssl
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import __version__
from ..config import CompanionConfig, save_config
from ..device_lock import device_operation
from ..features import auto_runs, sd_formatter
from ..features.battery import get_battery_and_sleep_diagnostics
from ..features.capabilities import (
    NeedsHandheldError,
    inspect_capabilities,
    run_capability_setup_action,
)
from ..features.cleaner import preview_or_clean_orphaned_caches
from ..features.health import run_health_audit
from ..features.media import _normalize_media_kind, list_handheld_media
from ..features.mods import (
    discover_moddable_games,
    install_mod_via_transport,
    is_anti_cheat_protected,
    list_installed_mods,
    list_mod_backups,
    rollback_mod_backup_via_transport,
    search_smapi_mods,
    toggle_or_remove_mod_via_transport,
)
from ..features.mods.archive import (
    inspect_mod_archive,
    parse_fomod_xml,
    read_fomod_xml_from_archive,
)
from ..features.mods.discovery import infer_mod_adapter, normalize_mod_adapter, steam_id_of
from ..features.mods.engines import resolve_mod_folder
from ..features.mods.search import search_mods
from ..features.mods.sources import curated_loaders
from ..features.mods.thunderstore import check_can_add, download_package, mods_to_add
from ..features.presets import PRESET_DEFINITIONS, apply_preset, inspect_presets
from ..features.rescue import (
    close_hung_application,
    is_protected_process,
    list_closable_games_and_launchers,
)
from ..features.save_picker import back_up_found, load_scan, without_left_out
from ..features.saves import (
    list_save_snapshots,
    preview_or_restore_save_snapshot,
    run_save_backup,
)
from ..features.snapshot import LOW_SPACE_CEILING_BYTES
from ..features.storage import (
    list_installed_games,
    preview_or_archive_steam_game,
    preview_or_move_steam_game,
    preview_or_restore_archived_game,
    run_steam_move_with_progress,
)
from ..features.streaming import (
    ALLOWED_STREAMING_LAUNCH_APPS,
    STREAMING_OPTIONS,
    inspect_streaming_and_emulation,
    launch_streaming_app,
)
from ..features.transfers import (
    _join_root_subpath,
    _parse_relative_segments,
    _validate_target_within_root,
    list_remote_directory,
    list_transfer_roots,
    send_file_to_handheld,
)
from ..features.travel import run_travel_readiness_check
from ..jobs import ProgressReporter
from ..locks import OperationLockedError
from ..safety import (
    SAFETY_SPACE_BUFFER_BYTES,
    SafetyViolationError,
    SpaceCheck,
    assert_safe_drive_letter,
    epoch_to_local_iso,
    send_http_json_response,
    sha256_file,
    validate_single_folder_name,
)
from ..safety import (
    local_iso_now as _now_local_iso,
)
from ..transport import LocalWindowsTransport
from ..transport.base import HandheldTransport
from ..web.demo_data import demo_battery, demo_processes, demo_travel
from ..web.server import (
    POWER_ACTIONS,
    _demo_snapshot,
    check_power_action_allowed,
    content_disposition,
    edit_config,
    run_power_action,
    run_sd_resume,
    update_shared_config,
)
from .auth import AuthenticatedClient, AuthError
from .auth import require_user_confirmation as _require_confirmation
from .errors import StructuredError
from .pairing import PairingError
from .tls import cancel_header_deadline
from .transfers import (
    MAX_CHUNK_SIZE,
    InsufficientSpaceError,
    RangeNotSatisfiableError,
    TransferError,
)

if TYPE_CHECKING:
    from .server import MobileServerState

MAX_JSON_BODY_BYTES = 1024 * 1024  # 1 MiB
MAX_PAIR_BODY_BYTES = 64 * 1024  # 64 KiB
BODY_DEADLINE_BASE_SECONDS = 15.0
MIN_BODY_BYTES_PER_SECOND = 32 * 1024
MAX_CATALOG_ARCHIVE_BYTES = 256 * 1024 * 1024  # 256 MiB ceiling for direct catalog zips
ALLOWED_CATALOG_HOSTS = (
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
    "codeload.github.com",
    "thunderstore.io",
    "gcdn.thunderstore.io",
)

_ADAPTER_BADGE_MAP: dict[str, str] = {
    "smapi": "SMAPI",
    "cyberpunk": "RED4ext",
    "red4ext": "RED4ext",
    "balatro": "Lovely",
    "lovely": "Lovely",
    "celeste": "Everest",
    "everest": "Everest",
    "hollow-knight": "Lumafly",
    "hollow_knight": "Lumafly",
    "lumafly": "Lumafly",
    "bg3": "BG3",
    "bepinex": "BepInEx",
    "generic": "Generic",
}


def _normalize_adapter_badge(raw_adapter: str) -> str:
    clean = (raw_adapter or "").strip()
    if clean in _ADAPTER_BADGE_MAP.values():
        return clean
    return _ADAPTER_BADGE_MAP.get(clean.lower(), "Generic")


def _enrich_doctor_for_mobile_contract(
    audit: dict[str, Any],
    audit_log: list[dict[str, Any]],
    *,
    generated_at: str,
) -> dict[str, Any]:
    hw = dict(audit.get("hardware") or {})
    env = dict(audit.get("environment") or {})
    sys_d = dict(audit.get("system") or {})

    model = str(hw.get("friendly_name") or hw.get("model") or "Windows Handheld")
    bios_ver = str(sys_d.get("bios_version") or hw.get("bios_version") or "Unknown")
    gpu_ver = str(sys_d.get("gpu_driver_version") or hw.get("gpu_driver_version") or "Unknown")
    wifi_name = str(sys_d.get("wifi_adapter") or hw.get("wifi_adapter") or "Wi-Fi Adapter")
    os_caption = str(hw.get("os_caption") or "Windows 11")
    os_build = str(hw.get("os_build") or "")
    os_str = f"{os_caption} {os_build}".strip()

    storage_health: list[dict[str, Any]] = []
    for raw_v in (env.get("volumes") or []):
        if not isinstance(raw_v, dict):
            continue
        let = str(raw_v.get("letter") or raw_v.get("drive") or "C").rstrip(":").strip().upper() or "C"
        fs_name = str(raw_v.get("fs") or raw_v.get("filesystem") or "NTFS")
        tot_b = max(0, int(raw_v.get("total_bytes") or 0))
        free_b = max(0, int(raw_v.get("free_bytes") or 0))
        free_pct = round((free_b / tot_b) * 100.0, 1) if tot_b > 0 else 100.0
        if free_pct < 10.0 and free_b < LOW_SPACE_CEILING_BYTES:
            v_status = "low_space"
        elif fs_name.lower() == "exfat":
            v_status = "advisory"
        else:
            v_status = "healthy"
        free_gib = free_b / (1024**3)
        storage_health.append({
            "drive": f"{let}:",
            "filesystem": fs_name,
            "free_percent": free_pct,
            "status": v_status,
            "note": f"{free_gib:.2f} GiB free ({fs_name})",
        })

    readings = (sys_d.get("defender_enabled"), sys_d.get("realtime_protection"))
    protection_on = all(r is not None and bool(r) for r in readings)
    if protection_on:
        protection_status, protection_detail = "ok", "Antivirus and real-time protection are active"
    elif any(r is not None and not r for r in readings):
        protection_status = "failed"
        protection_detail = "Windows Security reports that antivirus or real-time protection is off"
    else:
        protection_status = "unknown"
        protection_detail = "Could not read the Windows Security status. Check it on the handheld."
    security_checks = [
        {
            "id": "defender_realtime",
            "label": "Windows Security Real-Time Protection",
            "passed": protection_on,
            "status": protection_status,
            "detail": protection_detail,
        },
        {
            "id": "private_firewall_scope",
            "label": "Private Network Firewall Scope",
            "passed": False,
            "status": "not_checked",
            "detail": "Not checked from here. Confirm on the handheld that the Companion firewall rule is Private only.",
        },
        {
            "id": "spki_tls_pin",
            "label": "Signed Request over TLS",
            "passed": True,
            "status": "ok",
            "detail": "This request arrived over TLS with a valid signature from this paired phone",
        },
    ]

    norm_log: list[dict[str, Any]] = []
    for entry in (audit_log or []):
        if not isinstance(entry, dict):
            continue
        raw_out = str(entry.get("outcome") or "ok").strip().lower()
        if raw_out in ("ok", "completed", "scheduled"):
            out_enum = "ok"
        elif raw_out == "preview":
            out_enum = "preview"
        elif raw_out == "blocked":
            out_enum = "blocked"
        else:
            out_enum = "failed"
        act_str = str(entry.get("action") or "audit")
        norm_log.append({
            "timestamp": str(entry.get("timestamp") or generated_at),
            "initiator": str(entry.get("initiator") or "system"),
            "action": act_str,
            "outcome": out_enum,
            "summary": str(entry.get("summary") or f"{act_str} ({raw_out})"),
        })

    return {
        "ok": True,
        "read_only": True,
        "generated_at": generated_at,
        **audit,
        "hardware_summary": {
            "model": model,
            "bios_version": bios_ver,
            "gpu_driver_version": gpu_ver,
            "wifi_adapter": wifi_name,
            "os_build": os_str,
        },
        "storage_health": storage_health,
        "security_checks": security_checks,
        "warnings": [str(w) for w in (audit.get("warnings") or [])],
        "audit_log": norm_log,
    }


def _normalize_games_for_mobile_contract(inv: dict[str, Any]) -> dict[str, Any]:
    vol_fs_by_letter: dict[str, str] = {}
    for v in (inv.get("volumes") or []):
        if isinstance(v, dict):
            let = str(v.get("letter") or v.get("drive") or "").rstrip(":").strip().upper()
            if let:
                vol_fs_by_letter[let] = str(v.get("fs") or v.get("filesystem") or "NTFS")

    norm_games: list[dict[str, Any]] = []
    for raw_g in (inv.get("games") or []):
        if not isinstance(raw_g, dict):
            continue
        g = dict(raw_g)
        store = str(g.get("store") or "steam").strip().lower()
        if store not in ("steam", "steam_archived", "xbox", "epic", "gog", "custom"):
            store = "custom"
        let = str(g.get("drive") or "C").rstrip(":").strip().upper() or "C"
        fs_name = str(g.get("filesystem") or g.get("fs") or vol_fs_by_letter.get(let) or "NTFS")
        inst_path = str(g.get("install_path") or g.get("install_dir") or "")
        size_b = max(0, int(g.get("size_bytes") or 0))
        if g.get("can_move_to_sd") is not None:
            can_move = bool(g["can_move_to_sd"])
        else:
            can_move = store in ("steam", "steam_archived")
        raw_adp = str(g.get("adapter") or infer_mod_adapter(str(g.get("name") or ""), steam_id_of(g), str(g.get("store") or "")))
        item: dict[str, Any] = {
            **g,
            "id": str(g.get("id") or g.get("name") or ""),
            "store": store,
            "name": str(g.get("name") or ""),
            "drive": f"{let}:",
            "filesystem": fs_name,
            "install_path": inst_path,
            "install_dir": str(g.get("install_dir") or inst_path),
            "size_bytes": size_b,
            "can_move_to_sd": can_move,
            "adapter": _normalize_adapter_badge(raw_adp),
        }
        if not can_move and not item.get("lock_reason"):
            if store == "xbox":
                item["lock_reason"] = "Use the Xbox app on the handheld to move this game."
            else:
                item["lock_reason"] = "Use this game's own store app on the handheld to move it."
        norm_games.append(item)

    return {"ok": True, **inv, "games": norm_games}


def _enrich_steam_move_preview(
    raw: dict[str, Any],
    *,
    appid: str,
    dest_drive: str,
) -> dict[str, Any]:
    clean_let = str(raw.get("dest_drive") or dest_drive or "D").rstrip(":").strip().upper() or "D"
    size_b = max(0, int(raw.get("size_bytes") or 0))
    dest_free = int(raw.get("dest_free_bytes") if raw.get("dest_free_bytes") is not None else (200 * 1024**3))
    free_after = int(
        raw.get("free_bytes_after_move")
        if raw.get("free_bytes_after_move") is not None
        else (dest_free - size_b)
    )
    dest_fs = str(
        raw.get("dest_filesystem")
        or raw.get("dest_fs")
        or ("exFAT" if clean_let == "D" else "NTFS")
    )
    from_p = str(raw.get("from_path") or raw.get("from") or "")
    to_p = str(raw.get("to_path") or raw.get("to") or f"{clean_let}:\\SteamLibrary")
    g_name = str(raw.get("game_name") or raw.get("game") or appid)
    blocking = list(raw.get("blocking_processes") or [])
    steam_run = bool(raw.get("steam_running", False))
    return {
        **raw,
        "dry_run": True,
        "appid": str(raw.get("appid") or appid),
        "game": g_name,
        "game_name": g_name,
        "from": from_p,
        "from_path": from_p,
        "to": to_p,
        "to_path": to_p,
        "dest_drive": f"{clean_let}:",
        "dest_fs": dest_fs,
        "dest_filesystem": dest_fs,
        "size_bytes": size_b,
        "free_bytes_after_move": free_after,
        "buffer_bytes_required": int(raw.get("buffer_bytes_required") or SAFETY_SPACE_BUFFER_BYTES),
        "steam_running": steam_run,
        "blocking_processes": blocking,
        "safety_steps": list(raw.get("safety_steps") or []),
        "advisories": list(raw.get("advisories") or []),
        "can_proceed": bool(raw.get("can_proceed", (not steam_run and not blocking))),
    }


def _normalize_file_roots_for_mobile_contract(raw: dict[str, Any]) -> dict[str, Any]:
    norm_roots: list[dict[str, Any]] = []
    for r in (raw.get("roots") or []):
        if not isinstance(r, dict):
            continue
        win_p = str(r.get("windows_path") or r.get("path") or "")
        free_b = max(0, int(r["free_bytes"])) if r.get("free_bytes") is not None else 0
        norm_roots.append({
            **r,
            "windows_path": win_p,
            "path": str(r.get("path") or win_p),
            "free_bytes": free_b,
            "writable": bool(r.get("writable", False)),
        })
    return {**raw, "ok": True, "roots": norm_roots}


def _normalize_file_list_for_mobile_contract(raw: dict[str, Any], *, root_id: str) -> dict[str, Any]:
    eff_root = str(raw.get("root") or raw.get("root_id") or root_id)
    cur_rel = str(raw.get("current_path") if raw.get("current_path") is not None else (raw.get("rel_path") or ""))
    return {
        **raw,
        "ok": True,
        "root": eff_root,
        "root_id": eff_root,
        "current_path": cur_rel,
        "entries": list(raw.get("entries") or []),
    }


def _normalize_save_snapshots_for_mobile_contract(raw: dict[str, Any]) -> dict[str, Any]:
    out_snaps: list[dict[str, Any]] = []
    for s in (raw.get("snapshots") or []):
        if not isinstance(s, dict):
            continue
        sid = str(s.get("snapshot_id") or "")
        kind = str(s.get("kind") or s.get("engine") or "native_folders").strip().lower()
        allowed_engines = {"ludusavi", "native_folders", "emudeck_zip", "zip_archive", "pre_restore"}
        eng = kind if kind in allowed_engines else "native_folders"
        arch_rel = str(
            s.get("archive_rel_path")
            or (sid if sid.lower().endswith(".zip") else f"{sid}.zip")
        )
        sha_val = str(s.get("sha256") or "")
        full_p = str(s.get("path") or "")
        if not sha_val and full_p and sid.lower().endswith(".zip"):
            p_obj = Path(full_p)
            if p_obj.is_file() and not p_obj.is_symlink():
                with contextlib.suppress(OSError):
                    sha_val = sha256_file(p_obj).lower()
        out_snaps.append({
            **s,
            "snapshot_id": sid,
            "created_at": str(s.get("created_at") or _now_local_iso()),
            "engine": eng,
            "game_count": max(0, int(s.get("game_count") or 0)),
            "size_bytes": max(0, int(s.get("size_bytes") or 0)),
            "archive_rel_path": arch_rel,
            "sha256": sha_val,
        })
    return {**raw, "ok": True, "snapshots": out_snaps}


def _enrich_save_backup_preview(raw: dict[str, Any]) -> dict[str, Any]:
    raw_eng = str(raw.get("engine") or "native_folders").strip().lower()
    eng = "ludusavi" if raw_eng == "ludusavi" else "native_folders"
    summary = raw.get("games_summary") if isinstance(raw.get("games_summary"), dict) else {}
    games_raw = summary.get("games") if isinstance(summary.get("games"), list) else []
    detected_names: list[str] = []
    tot_files = 0
    for g in games_raw:
        if isinstance(g, dict):
            nm = str(g.get("name") or "").strip()
            if nm:
                detected_names.append(nm)
            tot_files += max(0, int(g.get("files") or 0))
        elif isinstance(g, str) and g.strip():
            detected_names.append(g.strip())
    est_bytes = max(
        0,
        int(
            raw.get("estimated_bytes")
            if raw.get("estimated_bytes") is not None
            else (summary.get("total_bytes") or 0)
        ),
    )
    return {
        **raw,
        "ok": bool(raw.get("ok", True)),
        "dry_run": True,
        "engine": eng,
        "target_dir": str(raw.get("target_dir") or raw.get("backup_dir") or ""),
        "detected_games": list(raw.get("detected_games") or detected_names),
        "total_files": max(0, int(raw.get("total_files") if raw.get("total_files") is not None else tot_files)),
        "estimated_bytes": est_bytes,
        "left_out_games": [str(n) for n in raw.get("left_out_games") or []],
    }


def _enrich_save_restore_preview(raw: dict[str, Any], *, snapshot_id: str) -> dict[str, Any]:
    targets = raw.get("targets") if isinstance(raw.get("targets"), list) else []
    games_list = [
        str(t.get("label") or "").strip()
        for t in targets
        if isinstance(t, dict) and str(t.get("label") or "").strip()
    ]
    if not games_list:
        games_list = list(raw.get("games_to_restore") or [snapshot_id])
    conflicts = list(raw.get("running_game_conflicts") or [])
    return {
        **raw,
        "ok": True,
        "dry_run": True,
        "snapshot_id": str(raw.get("snapshot_id") or snapshot_id),
        "snapshot_created_at": str(raw.get("snapshot_created_at") or raw.get("created_at") or _now_local_iso()),
        "games_to_restore": games_list,
        "total_bytes": max(0, int(raw.get("total_bytes") or 0)),
        "will_create_pre_restore_snapshot": True,
        "running_game_conflicts": conflicts,
        "can_proceed": bool(raw.get("can_proceed", len(conflicts) == 0)),
    }


def _normalize_mod_game_summary(
    g: dict[str, Any],
    *,
    mod_dir: str = "",
    mods: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    gid = str(g.get("game_id") or g.get("id") or g.get("name") or "")
    inst_dir = str(g.get("install_dir") or g.get("install_path") or "")
    raw_adp = str(g.get("adapter") or infer_mod_adapter(str(g.get("name") or ""), steam_id_of(g), str(g.get("store") or "")))
    eff_mod_dir = str(mod_dir or g.get("mod_dir") or "")
    if not eff_mod_dir and inst_dir:
        with contextlib.suppress(Exception):
            eff_mod_dir = resolve_mod_folder(inst_dir, raw_adp.lower())
    if mods is not None:
        en_cnt = sum(1 for m in mods if isinstance(m, dict) and bool(m.get("enabled", True)))
        dis_cnt = sum(1 for m in mods if isinstance(m, dict) and not bool(m.get("enabled", True)))
    else:
        en_cnt = max(0, int(g.get("enabled_count") or 0))
        dis_cnt = max(0, int(g.get("disabled_count") or 0))
    return {
        **g,
        "id": str(g.get("id") or gid),
        "game_id": gid,
        "name": str(g.get("name") or gid),
        "adapter": _normalize_adapter_badge(raw_adp),
        "raw_adapter": raw_adp.lower(),
        "mod_dir": eff_mod_dir,
        "enabled_count": en_cnt,
        "disabled_count": dis_cnt,
    }


def _normalize_mods_games_for_mobile_contract(raw: dict[str, Any]) -> dict[str, Any]:
    active_out = [
        _normalize_mod_game_summary(g)
        for g in (raw.get("active") or [])
        if isinstance(g, dict)
    ]
    excl_out: list[dict[str, Any]] = []
    for e in (raw.get("excluded") or []):
        if not isinstance(e, dict):
            continue
        nm = str(e.get("name") or e.get("id") or "")
        ac_locked = bool(
            e.get("anti_cheat_protected")
            or e.get("reason") == "anti_cheat_locked"
            or is_anti_cheat_protected(
                nm,
                str(e.get("install_dir") or ""),
                has_anticheat_binaries=bool(e.get("has_anticheat_binaries", False)),
            )
        )
        excl_out.append({
            **e,
            "key": str(e.get("id") or nm),
            "game_id": str(e.get("id") or nm),
            "name": nm,
            "anti_cheat_protected": ac_locked,
            "reason": "anti_cheat_locked" if ac_locked else "user_hidden",
            "can_unexclude": not ac_locked,
            "exclude_reason": str(
                e.get("exclude_reason")
                or (
                    "Locked: online anti-cheat could ban your account for mods."
                    if ac_locked
                    else "You hid this game."
                )
            ),
        })
    tot = max(len(active_out) + len(excl_out), int(raw.get("total_scanned") or 0))
    return {
        "ok": True,
        "active": active_out,
        "excluded": excl_out,
        "total_scanned": tot,
    }


def _normalize_mod_detail_for_mobile_contract(
    game: dict[str, Any],
    *,
    mod_dir: str,
    mods: list[dict[str, Any]],
    backups: list[dict[str, Any]],
) -> dict[str, Any]:
    norm_mods: list[dict[str, Any]] = []
    for m in (mods or []):
        if not isinstance(m, dict):
            continue
        norm_mods.append({
            **m,
            "name": str(m.get("name") or ""),
            "enabled": bool(m.get("enabled", True)),
            "is_dir": bool(m.get("is_dir", True)),
        })
    norm_baks: list[dict[str, Any]] = []
    for b in (backups or []):
        if not isinstance(b, dict):
            continue
        bid = str(b.get("backup_id") or "")
        act = str(b.get("action") or "backup")
        target_lbl = str(b.get("mod_name") or b.get("game_name") or bid)
        norm_baks.append({
            **b,
            "backup_id": bid,
            "created_at": str(b.get("created_at") or _now_local_iso()),
            "action": act,
            "file_count": max(0, int(b.get("file_count") or len(b.get("files") or []))),
            "summary": str(b.get("summary") or f"Files kept before a change ({act}: {target_lbl})"),
        })
    game_summary = _normalize_mod_game_summary(game, mod_dir=mod_dir, mods=norm_mods)
    return {
        "ok": True,
        "game": game_summary,
        "mod_dir": game_summary["mod_dir"],
        "mods": norm_mods,
        "backups": norm_baks,
    }


_THUNDERSTORE_DOWNLOAD = re.compile(r"https://thunderstore\.io/package/download/([^/?#]+)/([^/?#]+)/?(?:[^/?#]+/?)?")


def _phone_mod_rows(found: list[dict[str, Any]], *, with_nexus: bool) -> list[dict[str, Any]]:
    """Give each search result the one address the phone uses: a file to install, or a page to open."""
    rows = []
    for item in found:
        if item.get("source") == "nexus" and not with_nexus:
            continue  # phone apps from before 23 December 2026 refuse the whole list if it names Nexus Mods
        owner, _, name = str(item.get("package") or "").rpartition("-")
        if owner:
            # Leaves out the version: installing looks up the newest one and the mods it needs.
            # SMAPI has the same kind of address, because older phone apps only know that one.
            url = f"https://thunderstore.io/package/download/{owner}/{name}/"
            source = "github" if name == "SMAPI" else "thunderstore"
            if item.get("phone_note"):
                item = {**item, "description": f"{item.get('description')} {item['phone_note']}"}
        else:
            url, source = str(item.get("download_url") or item.get("page_url") or ""), item.get("source")
        rows.append({**item, "id": url, "download_url": url, "source": source})
    return rows


def _normalize_catalog_items_for_mobile_contract(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    norm: list[dict[str, Any]] = []
    for idx, it in enumerate(results or []):
        if not isinstance(it, dict):
            continue
        raw_src = str(it.get("source") or "github").strip().lower()
        if raw_src not in ("smapi.io", "github", "thunderstore", "nexus"):
            raw_src = "github"
        dl_url = str(it.get("download_url") or "").strip()
        if not dl_url.lower().startswith("https://"):
            continue
        summary = str(it.get("summary") or it.get("description") or it.get("name") or "")
        cid = str(it.get("id") or it.get("repo") or it.get("package") or it.get("name") or f"catalog_{idx}")
        norm.append({
            **it,
            "id": cid,
            "name": str(it.get("name") or cid),
            "version": str(it.get("version") or "latest"),
            "source": raw_src,
            "summary": summary,
            "description": str(it.get("description") or summary),
            "download_url": dl_url,
        })
    return norm


def _normalize_presets_status_for_mobile_contract(raw: dict[str, Any]) -> dict[str, Any]:
    cur = dict(raw.get("current") or raw)
    is_admin = bool(cur.get("is_admin", raw.get("is_admin", False)))
    has_backup = bool(cur.get("has_backup", raw.get("has_backup", False)))
    all_hib = bool(cur.get("all_schemes_hibernate", raw.get("all_schemes_hibernate", False)))
    wake_guard_on = bool(
        cur.get("bag_safe_wake_guard_enabled", raw.get("bag_safe_wake_guard_enabled", False))
    )
    fast_on = bool(cur.get("fast_startup_enabled", raw.get("fast_startup_enabled", False)))
    scheme_count = max(0, int(cur.get("scheme_count") if cur.get("scheme_count") is not None else 4))

    presets_arr: list[dict[str, Any]] = []
    for pid, meta in PRESET_DEFINITIONS.items():
        if pid == "hibernate_on_power_button":
            applied = all_hib
        elif pid == "bag_safe_wake_guard":
            applied = wake_guard_on
        else:
            applied = not fast_on
        presets_arr.append({
            "id": pid,
            "title": str(meta["title"]),
            "summary": str(meta["summary"]),
            "default_description": str(meta["default_description"]),
            "requires_admin": bool(meta.get("requires_admin", False)),
            "currently_applied": bool(applied),
        })
    if raw.get("_parsed_ok") is False:
        presets_arr = []  # Nothing could be read, so none of them is known to be on or off.
    return {
        "ok": True,
        "is_admin": is_admin,
        "has_backup": has_backup,
        "scheme_count": scheme_count,
        "fast_startup_enabled": fast_on,
        "all_schemes_hibernate": all_hib,
        "bag_safe_wake_guard_enabled": wake_guard_on,
        "current": cur,
        "preset_definitions": PRESET_DEFINITIONS,
        "presets": presets_arr,
    }


def _enrich_preset_apply_response(
    raw: dict[str, Any],
    *,
    preset_id: str,
    dry_run: bool,
    is_admin: bool | None = None,
) -> dict[str, Any]:
    meta = PRESET_DEFINITIONS.get(preset_id, {})
    title = str(
        raw.get("title")
        or meta.get("title")
        or ("Restore Saved Power Settings" if preset_id == "restore_windows_defaults" else preset_id)
    )
    req_admin = bool(
        raw.get("requires_admin")
        if raw.get("requires_admin") is not None
        else meta.get("requires_admin", preset_id == "restore_windows_defaults")
    )
    summary_str = str(raw.get("summary") or raw.get("output") or title)
    if dry_run:
        admin_ok = True if (not req_admin or is_admin is None) else bool(is_admin)
        return {
            **raw,
            "ok": bool(raw.get("ok", True)),
            "dry_run": True,
            "preset_id": preset_id,
            "title": title,
            "summary": summary_str,
            "changes_summary": list(raw.get("changes_summary") or [summary_str]),
            "rollback_note": str(
                raw.get("rollback_note")
                or raw.get("undo_note")
                or "Reversible anytime via Restore Saved Power Settings."
            ),
            "requires_admin": req_admin,
            "can_proceed": (not bool(raw.get("deprecated", False))) and admin_ok,
        }
    return {
        **raw,
        "ok": bool(raw.get("ok", True)),
        "dry_run": False,
        "preset_id": preset_id,
        "message": str(raw.get("message") or raw.get("output") or summary_str),
    }


def _normalize_streaming_for_mobile_contract(raw: dict[str, Any]) -> dict[str, Any]:
    detected = dict(raw.get("detected") or {})
    emu_roots = list(raw.get("emulation_roots") or [])
    emu_note = f"{emu_roots[0]} library linked" if emu_roots else "Not detected"
    apps = [
        {
            "app_id": "moonlight",
            "label": "Moonlight PC Streaming",
            "category": "pc_streaming",
            "installed": bool(detected.get("moonlight", False)),
            "detail": "Installed" if detected.get("moonlight") else "Not detected",
        },
        {
            "app_id": "chiaki_ng",
            "label": "chiaki-ng Console Remote Play",
            "category": "console_remote",
            "installed": bool(detected.get("chiaki_ng", False)),
            "detail": "Installed" if detected.get("chiaki_ng") else "Not detected",
        },
        {
            "app_id": "xbox_app",
            "label": "Xbox App & Cloud Gaming",
            "category": "console_remote",
            "installed": bool(detected.get("xbox_app_installed", True)),
            "detail": "Windows Xbox App detected" if detected.get("xbox_app_installed", True) else "Not detected",
        },
        {
            "app_id": "greenlight",
            "label": "Greenlight Remote Play",
            "category": "console_remote",
            "installed": bool(detected.get("greenlight", False)),
            "detail": "Installed" if detected.get("greenlight") else "Not detected",
        },
        {
            "app_id": "es_de",
            "label": "ES-DE Frontend (EmuDeck)",
            "category": "emulation",
            "installed": bool(detected.get("es_de", False)),
            "detail": emu_note if detected.get("es_de") else "Not detected",
        },
        {
            "app_id": "steam_bigpicture",
            "label": "Steam Big Picture Mode",
            "category": "launcher",
            "installed": True,
            "detail": "Steam made for a controller",
        },
    ]
    return {
        **raw,
        "ok": True,
        "apps": apps,
        "gamepad_mode_reminder": (
            "If the controls do nothing in these apps, set Control Mode to Gamepad in Armoury Crate."
        ),
    }


def _normalize_cleaner_for_mobile_contract(raw: dict[str, Any]) -> dict[str, Any]:
    dry_run = bool(raw.get("dry_run", True))
    norm_items: list[dict[str, Any]] = []
    tot_files = 0
    for it in (raw.get("items") or []):
        if not isinstance(it, dict):
            continue
        raw_kind = str(it.get("kind") or "")
        kind = "expired_staging" if raw_kind == "expired_staging" else "steam_shadercache"
        fcnt = max(0, int(it.get("file_count") if it.get("file_count") is not None else (it.get("files") or 0)))
        sbytes = max(0, int(it.get("size_bytes") if it.get("size_bytes") is not None else (it.get("bytes") or 0)))
        tot_files += fcnt
        entry: dict[str, Any] = {
            "kind": kind,
            "path": str(it.get("path") or ""),
            "file_count": fcnt,
            "size_bytes": sbytes,
        }
        if it.get("appid"):
            entry["appid"] = str(it["appid"])
        norm_items.append(entry)

    reclaim_b = max(
        0,
        int(
            raw.get("total_reclaimable_bytes")
            if raw.get("total_reclaimable_bytes") is not None
            else (raw.get("reclaimable_bytes") or 0)
        ),
    )
    out: dict[str, Any] = {
        "ok": True,
        "dry_run": dry_run,
        "total_files": tot_files if dry_run else 0,
        "total_reclaimable_bytes": reclaim_b if dry_run else 0,
        "items": norm_items if dry_run else [],
        "skipped_protected_note": (
            "Only leftovers from games you have uninstalled. Installed games and your own files are not touched."
        ),
    }
    if not dry_run:
        out["cleaned_count"] = max(
            0,
            int(
                raw.get("cleaned_count")
                if raw.get("cleaned_count") is not None
                else (raw.get("removed_count") or 0)
            ),
        )
        out["freed_bytes"] = max(0, int(raw.get("freed_bytes") or 0))
    return out


class ApiError(StructuredError):
    """Structured error mapped directly to the /api/v1/* JSON error envelope."""


def classify_safety_error(exc: SafetyViolationError) -> ApiError:
    """Map a SafetyViolationError onto the canonical /api/v1/* error code and HTTP status."""
    msg = str(exc)
    low = msg.lower()
    if isinstance(exc, InsufficientSpaceError) or "not enough free space" in low or "insufficient" in low:
        return ApiError("INSUFFICIENT_SPACE", msg, status=400)
    if "steam is currently running" in low:
        return ApiError(
            "STEAM_RUNNING",
            msg,
            status=409,
            details={"blocking_processes": ["steam.exe"]},
        )
    if "exfat" in low and ("xbox" in low or "microsoft store" in low):
        return ApiError("EXFAT_UNSUPPORTED", msg, status=400)
    if "anti-cheat" in low:
        return ApiError("ANTI_CHEAT_LOCKED", msg, status=403, recoverable=False)
    if any(
        tok in low
        for tok in (
            "administrator permission",
            "requires administrator",
            "administrator rights",
            "administrator privilege",
            "as administrator",
        )
    ):
        return ApiError("ADMIN_REQUIRED", msg, status=403)
    return ApiError("SAFETY_VIOLATION", msg, status=400)


# Setup actions a phone may run without a fresh confirmation: they only change what the app shows or read status.
UNCONFIRMED_SETUP_ACTIONS = frozenset({
    "hide_capability",
    "show_capability",
    "probe_sunshine_host",
    "refresh_tailscale_status",
    "emudeck_installer_guide",
    "enable_mods_workspace",
})
PUBLIC_HANDHELD_FIELDS = ("id", "name", "mode")


def _catalog_host_allowed(host: str) -> bool:
    clean = (host or "").lower()
    return any(clean == allowed or clean.endswith(f".{allowed}") for allowed in ALLOWED_CATALOG_HOSTS)


class _CatalogRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Check every redirect target before connecting to it, not after the request has been made."""

    def redirect_request(
        self,
        req: Any,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Any:
        target = urllib.parse.urlparse(newurl)
        if target.scheme.lower() != "https" or not _catalog_host_allowed(target.hostname or ""):
            raise ApiError(
                "SAFETY_VIOLATION",
                "This mod's download leads to a site Ally Companion does not use, so it was stopped.",
                status=400,
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open_catalog_url(req: urllib.request.Request, *, timeout: int) -> Any:
    return urllib.request.build_opener(_CatalogRedirectHandler()).open(req, timeout=timeout)


def _enrich_sd_ntfs_preview(
    raw: dict[str, Any],
    *,
    sd_drive: str,
    cur_fs: str,
    clean_label: str,
    staging_drive: str,
    staging_location: str,
    used_files: int,
    used_bytes: int,
    stg_free: int,
    buffer_bytes: int,
    safety_steps: list[str],
) -> dict[str, Any]:
    blocking_list = list(raw.get("blocking_processes") or [])
    is_admin_avail = bool(raw.get("is_admin_available", True))
    return {
        **raw,
        "ok": True,
        "dry_run": True,
        "drive": sd_drive,
        "drive_letter": sd_drive,
        "current_fs": cur_fs,
        "current_filesystem": cur_fs,
        "target_fs": "NTFS",
        "target_filesystem": "NTFS",
        "label": clean_label,
        "staging_drive": staging_drive,
        "staging_location": staging_location,
        "detected_file_count": int(max(0, used_files)),
        "detected_used_bytes": int(max(0, used_bytes)),
        "used_bytes": int(max(0, used_bytes)),
        "staging_free_bytes": int(max(0, stg_free)),
        "buffer_bytes_required": int(max(0, buffer_bytes)),
        "blocking_processes": blocking_list,
        "requires_admin": True,
        "is_admin_available": is_admin_avail,
        "already_ntfs": cur_fs.upper() == "NTFS",
        "safety_steps": safety_steps,
        "workflow_steps": safety_steps,
        "warnings": list(raw.get("warnings") or []),
        "can_proceed": bool(
            cur_fs.upper() != "NTFS"
            and is_admin_avail
            and not blocking_list
            and raw.get("is_on_ac_power", True) is True
        ),
    }


def _normalize_fomod_steps_for_mobile(raw_steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for s_idx, step in enumerate(raw_steps or []):
        if not isinstance(step, dict):
            continue
        s_name = str(step.get("name") or f"Step {s_idx + 1}")
        s_slug = re.sub(r"[^a-zA-Z0-9]+", "_", s_name).strip("_").lower() or str(s_idx)
        s_id = str(step.get("id") or f"step_{s_idx}_{s_slug}")
        out_groups: list[dict[str, Any]] = []
        for g_idx, grp in enumerate(step.get("groups") or []):
            if not isinstance(grp, dict):
                continue
            g_name = str(grp.get("name") or f"Group {g_idx + 1}")
            g_slug = re.sub(r"[^a-zA-Z0-9]+", "_", g_name).strip("_").lower() or str(g_idx)
            g_id = str(grp.get("id") or f"group_{s_idx}_{g_idx}_{g_slug}")
            g_type = str(grp.get("type") or "SelectAny")
            if g_type not in (
                "SelectExactlyOne",
                "SelectAny",
                "SelectAtMostOne",
                "SelectAtLeastOne",
                "SelectAll",
            ):
                g_type = "SelectAny"
            raw_opts = grp.get("options") if isinstance(grp.get("options"), list) else (grp.get("plugins") or [])
            out_opts: list[dict[str, Any]] = []
            for p_idx, opt in enumerate(raw_opts):
                if not isinstance(opt, dict):
                    continue
                p_name = str(opt.get("name") or f"Option {p_idx + 1}")
                p_id = str(opt.get("id") or p_name)
                td = str(opt.get("type_descriptor") or opt.get("type") or "")
                rec = bool(opt.get("recommended", td.lower() == "recommended"))
                out_opts.append({
                    **opt,
                    "id": p_id,
                    "name": p_name,
                    "description": str(opt.get("description") or ""),
                    "recommended": rec,
                })
            out_groups.append({
                **grp,
                "id": g_id,
                "name": g_name,
                "type": g_type,
                "options": out_opts,
                "plugins": grp.get("plugins") if isinstance(grp.get("plugins"), list) else out_opts,
            })
        normalized.append({
            **step,
            "id": s_id,
            "name": s_name,
            "groups": out_groups,
        })
    return normalized


class MobileApiRequestHandler(BaseHTTPRequestHandler):
    """Handles TLS-secured /api/v1/* REST, chunked binary transfer, and SSE requests."""

    server_version = f"AllyCompanionMobile/{__version__}"
    protocol_version = "HTTP/1.1"

    @property
    def state(self) -> MobileServerState:
        return self.server.mobile_state  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        return

    def handle(self) -> None:
        with contextlib.suppress(
            ssl.SSLError,
            BrokenPipeError,
            ConnectionResetError,
            TimeoutError,
            OSError,
        ):
            super().handle()

    def _send_security_headers(self) -> None:
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")

    def _stop_server_soon(self) -> None:
        """Stop the server from another thread, leaving a moment to answer this request."""
        srv = self.server

        def _stop() -> None:
            with contextlib.suppress(Exception):
                srv.shutdown()

        timer = threading.Timer(0.15, _stop)
        timer.daemon = True
        timer.start()

    def _write_bytes(self, raw: bytes) -> None:
        with contextlib.suppress(BrokenPipeError, ConnectionResetError, OSError):
            self.wfile.write(raw)
            self.wfile.flush()

    def _send_json(self, status: int, payload: Any, *, extra_headers: dict[str, str] | None = None) -> None:
        send_http_json_response(
            self,
            status,
            payload,
            extra_headers=extra_headers,
            close_connection=True,
        )

    def _read_exact_body(self, *, max_bytes: int) -> bytes:
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ApiError("SAFETY_VIOLATION", "Invalid Content-Length header.", status=400) from exc
        if length < 0 or length > max_bytes:
            raise ApiError(
                "SAFETY_VIOLATION",
                "That was too large to send.",
                status=413,
            )
        if length == 0:
            return b""
        chunks: list[bytes] = []
        remaining = length
        # Total time allowed, so a client cannot hold a thread by sending one byte at a time.
        deadline = time.monotonic() + BODY_DEADLINE_BASE_SECONDS + length / MIN_BODY_BYTES_PER_SECOND
        while remaining > 0:
            part = self.rfile.read1(min(262_144, remaining)) if time.monotonic() < deadline else b""
            if not part:
                raise ApiError(
                    "SAFETY_VIOLATION",
                    "The connection was too slow or was lost. Try again.",
                    status=400,
                )
            chunks.append(part)
            remaining -= len(part)
        return b"".join(chunks)

    def _parse_json_body(self, raw: bytes) -> dict[str, Any]:
        if not raw or not raw.strip():
            return {}
        try:
            parsed = json.loads(raw.decode("utf-8", errors="strict"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ApiError("SAFETY_VIOLATION", "Malformed JSON request body.", status=400) from exc
        if not isinstance(parsed, dict):
            raise ApiError("SAFETY_VIOLATION", "JSON request body must be an object.", status=400)
        return parsed

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def _resolve_route_path(self, raw_path: str) -> tuple[str, str | None]:
        """Strip optional Mode B /api/v1/h/<handheld_id>/... prefix when role == 'bridge'."""
        if not raw_path.startswith("/api/v1/"):
            if raw_path == "/api/v1":
                return "/api/v1/", None
            raise ApiError("SAFETY_VIOLATION", f"Unsupported API path: {raw_path}", status=404)

        sub = raw_path[len("/api/v1/") :]
        if sub.startswith("h/"):
            if self.state.role != "bridge":
                raise ApiError(
                    "SAFETY_VIOLATION",
                    "Multi-handheld /api/v1/h/<handheld_id>/* routing requires bridge mode.",
                    status=400,
                )
            parts = sub.split("/", 2)
            if len(parts) < 3 or not parts[1].strip():
                raise ApiError("SAFETY_VIOLATION", "Missing handheld_id in bridge route.", status=400)
            handheld_id = urllib.parse.unquote(parts[1].strip())
            return f"/api/v1/{parts[2]}", handheld_id
        return raw_path, None

    def _dispatch(self, method: str) -> None:
        cancel_header_deadline(self)
        client_ip = str(self.client_address[0]) if self.client_address else "127.0.0.1"
        parsed_url = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed_url.query)

        try:
            route_path, handheld_id = self._resolve_route_path(parsed_url.path)

            # Explicitly block any /exec or shell execution path probes
            if "/exec" in route_path.lower() or route_path.endswith(("/powershell", "/python", "/shell")):
                raise ApiError(
                    "SAFETY_VIOLATION",
                    "Arbitrary command execution endpoints are prohibited on the mobile API.",
                    status=404,
                    recoverable=False,
                )

            # Unauthenticated discovery probe
            if method == "GET" and route_path == "/api/v1/ping":
                ping_payload: dict[str, Any] = {
                    "protocol_version": 1,
                    "device_id": self.state.pairing_manager.device_id,
                    "device_name": self.state.pairing_manager.device_name,
                    "role": self.state.role,
                    "pair_active": self.state.pairing_manager.has_active_session(),
                    "server_time_ms": int(time.time() * 1000),
                    "handheld_reachable": self.state.probe_handheld_reachable(handheld_id),
                }
                self._send_json(HTTPStatus.OK, ping_payload)
                return

            # Pairing token exchange
            if method == "POST" and route_path == "/api/v1/pair/complete":
                self.state.authenticator.ip_limiter.assert_allowed(client_ip)
                raw_body = self._read_exact_body(max_bytes=MAX_PAIR_BODY_BYTES)
                body = self._parse_json_body(raw_body)
                tok = str(body.get("pairing_token") or body.get("manual_code") or "").strip()
                try:
                    paired = self.state.pairing_manager.complete_pairing(
                        pairing_token=tok,
                        client_name=str(body.get("client_name") or "Mobile Phone"),
                        platform=str(body.get("platform") or "mobile"),
                        ed25519_pubkey_b64=str(body.get("ed25519_pubkey_b64") or ""),
                        confirm_pubkey_b64=str(body.get("confirm_public_key") or ""),
                        client_source=client_ip,
                    )
                except PairingError as exc:
                    if exc.status in (401, 429):
                        self.state.authenticator.ip_limiter.record_failure(client_ip)
                    self._send_json(exc.status, exc.to_envelope())
                    return
                self.state.record_audit(
                    initiator=f"mobile:{paired['client_id'][:8]}",
                    action="pair.complete",
                    outcome="ok",
                )
                self._send_json(HTTPStatus.OK, paired)
                return

            # Determine body limits & streaming rate-limit exemptions before reading payload
            chunk_match = re.fullmatch(
                r"/api/v1/transfers/uploads/(up_[0-9a-f]{24})/chunks/(\d+)",
                route_path,
            )
            is_chunk_put = method == "PUT" and chunk_match is not None
            is_stream_exempt = (
                is_chunk_put
                or (
                    method == "GET"
                    and (
                        route_path in ("/api/v1/transfers/downloads", "/api/v1/events")
                        or route_path.startswith("/api/v1/jobs/")
                    )
                )
            )
            max_body = (MAX_CHUNK_SIZE + 65536) if is_chunk_put else MAX_JSON_BODY_BYTES

            # Pre-validate headers/timestamp/replay/revocation BEFORE reading multi-MiB bodies
            self.state.authenticator.precheck_headers(headers=self.headers, client_ip=client_ip)
            raw_body = self._read_exact_body(max_bytes=max_body)
            client = self.state.authenticator.verify_request(
                method=method,
                raw_path_and_query=self.path,
                headers=self.headers,
                body=raw_body,
                client_ip=client_ip,
                high_risk=False,
                exempt_rate_limit=is_stream_exempt,
            )

            if is_chunk_put and chunk_match is not None:
                upload_id = chunk_match.group(1)
                chunk_index = int(chunk_match.group(2))
                chunk_sha = (self.headers.get("X-Chunk-Sha256") or "").strip()
                out = self.state.transfer_manager.put_chunk(
                    upload_id,
                    chunk_index,
                    raw_body,
                    expected_chunk_sha256=chunk_sha,
                )
                self._send_json(HTTPStatus.OK, out)
                return

            self._route_authenticated(
                method=method,
                route_path=route_path,
                query=query,
                raw_body=raw_body,
                client=client,
                handheld_id=handheld_id,
            )

        except AuthError as exc:
            self._send_json(exc.status, exc.to_envelope())
        except PairingError as exc:
            self._send_json(exc.status, exc.to_envelope())
        except RangeNotSatisfiableError as exc:
            self._send_json(
                HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE,
                exc.to_envelope(),
                extra_headers={"Content-Range": f"bytes */{exc.file_size}"},
            )
        except TransferError as exc:
            self._send_json(exc.status, exc.to_envelope())
        except OperationLockedError as exc:
            err = ApiError(
                "CONFLICT_LOCKED",
                str(exc),
                status=HTTPStatus.CONFLICT,
                details={
                    "holder": exc.holder,
                    "operation": exc.operation,
                    "job_id": exc.job_id,
                    "started_at": exc.started_at,
                },
            )
            self._send_json(err.status, err.to_envelope())
        except SafetyViolationError as exc:
            err = classify_safety_error(exc)
            self._send_json(err.status, err.to_envelope())
        except ApiError as exc:
            self._send_json(exc.status, exc.to_envelope())
        except Exception as exc:  # noqa: BLE001
            err = ApiError(
                "SAFETY_VIOLATION",
                f"Something went wrong on the handheld or computer: {exc}",
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
            )
            self._send_json(err.status, err.to_envelope())

    def _require_live_transport(
        self,
        handheld_id: str | None,
        *,
        probe: bool = False,
    ) -> tuple[HandheldTransport | None, str]:
        tx, data_root = self.state.resolve_transport(handheld_id)
        if tx is None:
            return None, data_root
        if probe:
            p = tx.probe()
            if not p.get("ok"):
                raise ApiError(
                    "HANDHELD_UNREACHABLE",
                    str(p.get("message") or "The handheld is asleep or not on Wi-Fi."),
                    status=HTTPStatus.SERVICE_UNAVAILABLE,
                    details={"probe": p},
                )
        return tx, data_root

    def _holder_label(self, client: AuthenticatedClient) -> str:
        return f"mobile:{client.client_name}"

    def _find_saves_to_back_up(self, tx: HandheldTransport, data_root: str, handheld_id: str | None) -> dict[str, Any]:
        found = run_save_backup(tx, dry_run=True, preferred_data_root=data_root)
        if not found.get("ok", True):
            raise SafetyViolationError(str(found.get("error") or "The saves could not be checked."))
        self.state.remember_save_list(handheld_id, found)
        return found

    def _submit_tracked_job(
        self,
        *,
        client: AuthenticatedClient,
        job_type: str,
        idempotency_key: str,
        fn: Any,
    ) -> None:
        clean_idem = (idempotency_key or "").strip()[:128]
        if clean_idem:
            cached_job = self.state.lookup_idempotent_job(client.client_id, job_type, clean_idem)
            if cached_job is not None:
                self._send_json(
                    HTTPStatus.ACCEPTED,
                    {
                        "ok": True,
                        "job_id": cached_job.job_id,
                        "status": cached_job.status,
                        "deduplicated": True,
                        "job": cached_job.to_dict(),
                    },
                )
                return

        holder = self._holder_label(client)

        def _wrapped(reporter: ProgressReporter) -> Any:
            started_iso = _now_local_iso()
            self.state.publish_event(
                "lock.changed",
                {
                    "locked": True,
                    "holder": holder,
                    "operation": job_type,
                    "job_id": reporter.job_id,
                    "active_lock": {
                        "holder": holder,
                        "operation": job_type,
                        "job_id": reporter.job_id,
                        "started_at": started_iso,
                    },
                },
            )
            try:
                res = fn(reporter)
                self.state.record_audit(holder, job_type, "completed")
                return res
            except Exception as exc:
                self.state.record_audit(holder, job_type, f"failed:{exc}")
                raise
            finally:
                self.state.invalidate_cache()
                self.state.publish_event(
                    "lock.changed",
                    {
                        "locked": False,
                        "holder": "",
                        "operation": "",
                        "job_id": reporter.job_id,
                        "active_lock": None,
                    },
                )

        rec = self.state.job_manager.submit(
            job_type,
            _wrapped,
            holder=holder,
            lock_manager=self.state.lock_manager,
        )
        if clean_idem:
            self.state.record_idempotent_job(client.client_id, job_type, clean_idem, rec.job_id)
        self._send_json(
            HTTPStatus.ACCEPTED,
            {
                "ok": True,
                "job_id": rec.job_id,
                "status": rec.status,
                "job": rec.to_dict(),
            },
        )

    def _resolve_mod_game(
        self,
        tx: HandheldTransport | None,
        data_root: str,
        game_id: str,
    ) -> dict[str, Any]:
        clean_id = urllib.parse.unquote((game_id or "").strip())
        if not clean_id:
            raise ApiError("SAFETY_VIOLATION", "Missing game_id.", status=400)

        if tx is None:
            snap = _demo_snapshot()
            all_demo = list(snap.get("games") or []) + list(snap.get("excluded") or [])
            matched = next(
                (
                    g
                    for g in all_demo
                    if str(g.get("id") or "").lower() == clean_id.lower()
                    or str(g.get("name") or "").lower() == clean_id.lower()
                ),
                None,
            )
        else:
            with self.state.config_lock:
                excluded_list = list(self.state.config.excluded_games or [])
                custom_targets = list(self.state.config.custom_mod_targets or [])
            disc = discover_moddable_games(
                tx,
                user_excluded=excluded_list,
                preferred_data_root=data_root,
                custom_targets=custom_targets,
            )
            pool = list(disc.get("active") or []) + list(disc.get("excluded") or [])
            matched = next(
                (
                    g
                    for g in pool
                    if str(g.get("id") or "").lower() == clean_id.lower()
                    or str(g.get("name") or "").lower() == clean_id.lower()
                ),
                None,
            )

        if matched is None:
            raise ApiError("SAFETY_VIOLATION", f"Game '{clean_id}' was not found.", status=404)
        if matched.get("anti_cheat_protected") or is_anti_cheat_protected(
            str(matched.get("name") or ""),
            str(matched.get("install_dir") or ""),
            has_anticheat_binaries=bool(matched.get("has_anticheat_binaries", False)),
        ):
            raise ApiError(
                "ANTI_CHEAT_LOCKED",
                f"{matched.get('name', clean_id)} uses online anti-cheat protection and is locked.",
                status=HTTPStatus.FORBIDDEN,
                recoverable=False,
            )
        return dict(matched)

    def _route_authenticated(
        self,
        *,
        method: str,
        route_path: str,
        query: dict[str, list[str]],
        raw_body: bytes,
        client: AuthenticatedClient,
        handheld_id: str | None,
    ) -> None:
        # ---- Paired Devices & TLS Rotation ----
        if method == "GET" and route_path == "/api/v1/devices":
            devices = []
            for d in self.state.pairing_manager.list_devices():
                raw_plat = str(d.get("platform") or "mobile").strip().lower()
                if raw_plat in ("ios", "ipados", "iphone", "ipad"):
                    norm_plat = "ios"
                elif raw_plat == "android":
                    norm_plat = "android"
                else:
                    norm_plat = "mobile"
                devices.append(
                    {
                        **d,
                        "platform": norm_plat,
                        "is_self": str(d.get("client_id") or "") == client.client_id,
                    }
                )
            self._send_json(HTTPStatus.OK, {"ok": True, "devices": devices})
            return

        dev_del_match = re.fullmatch(r"/api/v1/devices/([^/]+)", route_path)
        if method == "DELETE" and dev_del_match is not None:
            raw_target = urllib.parse.unquote(dev_del_match.group(1)).strip()
            target_cid = client.client_id if raw_target == "self" else raw_target
            if target_cid != client.client_id:
                raise ApiError(
                    "SAFETY_VIOLATION",
                    "A phone can only unpair itself. Remove other phones from Ally Companion on the PC or handheld.",
                    status=HTTPStatus.FORBIDDEN,
                )
            existed = self.state.pairing_manager.revoke_device(target_cid)
            if not existed and self.state.pairing_manager.get_device(target_cid) is None:
                raise ApiError("SAFETY_VIOLATION", f"Unknown device client_id: {target_cid}", status=404)
            self.state.record_audit(self._holder_label(client), "devices.revoke", "ok")
            self._send_json(HTTPStatus.OK, {"ok": True, "revoked_client_id": target_cid})
            return

        if method == "POST" and route_path == "/api/v1/tls/rotate":
            # Rotation breaks every other phone's pin, so it belongs to whoever is at the PC or handheld.
            raise ApiError(
                "SAFETY_VIOLATION",
                "The security certificate can only be replaced on the PC or handheld itself.",
                status=HTTPStatus.FORBIDDEN,
            )

        if method == "GET" and route_path == "/api/v1/handhelds":
            with self.state.config_lock:
                devices = [
                    {key: d.get(key) for key in PUBLIC_HANDHELD_FIELDS} for d in self.state.config.get_devices()
                ]
                active_id = self.state.config.active_device_id
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "role": self.state.role, "active_device_id": active_id, "handhelds": devices},
            )
            return

        # ---- Overview & Health ----
        if method == "GET" and route_path == "/api/v1/overview":
            force = query.get("force", ["0"])[0] == "1"
            overview = self.state.collect_overview(handheld_id=handheld_id, force=force)
            self._send_json(HTTPStatus.OK, overview)
            return

        if method == "GET" and route_path == "/api/v1/health/doctor":
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                snap = _demo_snapshot()
                audit = {
                    "hardware": snap["hardware"],
                    "environment": snap["environment"],
                    "system": snap["system"],
                    "warnings": snap["warnings"],
                }
            else:
                audit = run_health_audit(tx, preferred_data_root=data_root)
            self._send_json(
                HTTPStatus.OK,
                _enrich_doctor_for_mobile_contract(
                    audit,
                    self.state.get_audit_log(),
                    generated_at=_now_local_iso(),
                ),
            )
            return

        # ---- Storage & SD NTFS Migration ----
        if method == "GET" and route_path == "/api/v1/storage/games":
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                snap = _demo_snapshot()
                inv = {
                    "volumes": snap["environment"]["volumes"],
                    "steam_path": "C:\\Program Files (x86)\\Steam",
                    "steam_libraries": snap["environment"]["steam_libraries"],
                    "games": snap["games"],
                }
            else:
                inv = list_installed_games(tx, preferred_data_root=data_root)
            self._send_json(HTTPStatus.OK, _normalize_games_for_mobile_contract(inv))
            return

        if method == "POST" and route_path == "/api/v1/storage/move":
            body = self._parse_json_body(raw_body)
            appid = str(body.get("appid") or "").strip()
            dest_drive = str(body.get("dest_drive") or "").strip()
            action = str(body.get("action") or "move").strip().lower()
            dry_run = bool(body.get("dry_run", True))
            idem_key = str(body.get("idempotency_key") or "")
            if action not in ("move", "archive", "restore"):
                raise ApiError("SAFETY_VIOLATION", f"Unsupported storage action: {action!r}", status=400)
            if not dry_run:
                _require_confirmation(client)

            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                clean_drive = assert_safe_drive_letter(dest_drive or "D")
                if dry_run:
                    self._send_json(
                        HTTPStatus.OK,
                        _enrich_steam_move_preview(
                            {
                                "dry_run": True,
                                "action": action,
                                "game": "Stardew Valley",
                                "appid": appid or "413150",
                                "from": "C:\\Program Files (x86)\\Steam",
                                "to": f"{clean_drive}:\\SteamLibrary",
                                "dest_drive": clean_drive,
                                "size_gb": 0.73,
                                "size_bytes": 750 * 1024**2,
                                "advisories": [],
                                "safety_steps": [
                                    "Checks that Steam is closed",
                                    "Checks that there is enough free space",
                                    "Copies the game",
                                    "Compares every file with the original",
                                ],
                            },
                            appid=appid or "413150",
                            dest_drive=clean_drive,
                        ),
                    )
                    return

                def _demo_move_job(rep: ProgressReporter) -> dict[str, Any]:
                    rep.update(pct=50.0, stage="copying", message="Copying demo game files")
                    return {"ok": True, "appid": appid or "413150", "dest_drive": clean_drive}

                self._submit_tracked_job(
                    client=client,
                    job_type="storage.move",
                    idempotency_key=idem_key,
                    fn=_demo_move_job,
                )
                return

            def _run_preview() -> dict[str, Any]:
                if action == "archive":
                    return preview_or_archive_steam_game(
                        tx,
                        appid=appid,
                        archive_drive_letter=dest_drive,
                        dry_run=True,
                        preferred_data_root=data_root,
                    )
                if action == "restore":
                    return preview_or_restore_archived_game(
                        tx,
                        appid=appid,
                        dest_drive_letter=dest_drive or "C",
                        dry_run=True,
                        preferred_data_root=data_root,
                    )
                return preview_or_move_steam_game(
                    tx,
                    appid=appid,
                    dest_drive_letter=dest_drive,
                    dry_run=True,
                    preferred_data_root=data_root,
                )

            preview_data = _enrich_steam_move_preview(
                _run_preview(),
                appid=appid,
                dest_drive=dest_drive,
            )
            if dry_run:
                self._send_json(HTTPStatus.OK, preview_data)
                return

            def _move_worker(reporter: ProgressReporter) -> dict[str, Any]:
                if action == "archive":
                    return preview_or_archive_steam_game(
                        tx,
                        appid=appid,
                        archive_drive_letter=dest_drive,
                        dry_run=False,
                        preferred_data_root=data_root,
                    )
                if action == "restore":
                    return preview_or_restore_archived_game(
                        tx,
                        appid=appid,
                        dest_drive_letter=dest_drive or "C",
                        dry_run=False,
                        preferred_data_root=data_root,
                    )
                return run_steam_move_with_progress(
                    tx,
                    appid=appid,
                    dest_drive_letter=dest_drive,
                    preferred_data_root=data_root,
                    progress=reporter,
                )

            self._submit_tracked_job(
                client=client,
                job_type="storage.move",
                idempotency_key=idem_key,
                fn=_move_worker,
            )
            return

        if method == "POST" and route_path == "/api/v1/storage/migrate-sd-ntfs":
            self._handle_migrate_sd_ntfs(raw_body=raw_body, client=client, handheld_id=handheld_id)
            return

        if method == "POST" and route_path == "/api/v1/storage/resume-sd-restore":
            self._handle_resume_sd_restore(raw_body=raw_body, client=client, handheld_id=handheld_id)
            return

        if method == "POST" and route_path == "/api/v1/storage/clean-shader-cache":
            body = self._parse_json_body(raw_body)
            dry_run = bool(body.get("dry_run", True))
            if not dry_run:
                _require_confirmation(client)
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                demo_items = [
                    {
                        "kind": "steam_shadercache",
                        "appid": "1091500",
                        "path": "C:\\Program Files (x86)\\Steam\\steamapps\\shadercache\\1091500",
                        "file_count": 14,
                        "size_bytes": 256 * 1024**2,
                    }
                ]
                self._send_json(
                    HTTPStatus.OK,
                    _normalize_cleaner_for_mobile_contract(
                        {
                            "dry_run": dry_run,
                            "items": demo_items,
                            "reclaimable_bytes": 256 * 1024**2,
                            "removed_count": 0 if dry_run else len(demo_items),
                            "freed_bytes": 0 if dry_run else 256 * 1024**2,
                        }
                    ),
                )
                return
            if dry_run:
                raw_clean = preview_or_clean_orphaned_caches(
                    tx,
                    dry_run=True,
                    preferred_data_root=data_root,
                )
            else:
                with self.state.lock_manager.acquire(
                    "storage.clean_shader_cache",
                    holder=self._holder_label(client),
                ):
                    raw_clean = preview_or_clean_orphaned_caches(
                        tx,
                        dry_run=False,
                        preferred_data_root=data_root,
                    )
                self.state.invalidate_cache()
                self.state.record_audit(self._holder_label(client), "storage.clean_shader_cache", "ok")
            if not raw_clean.get("ok", True):
                raise SafetyViolationError(
                    str(raw_clean.get("error") or "The leftover files could not be deleted.")
                )
            self._send_json(HTTPStatus.OK, _normalize_cleaner_for_mobile_contract(raw_clean))
            return

        # ---- Allowlisted File Browser & Chunked Transfers ----
        if method == "GET" and route_path == "/api/v1/files/roots":
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                _, demo_env, roots_map, _ = self.state.transfer_manager._discover_env_and_roots(None)
                raw_roots = {
                    "ok": True,
                    "backup_root": demo_env.backup_root,
                    "roots": list(roots_map.values()),
                }
            else:
                raw_roots = list_transfer_roots(tx, preferred_data_root=data_root)
            self._send_json(HTTPStatus.OK, _normalize_file_roots_for_mobile_contract(raw_roots))
            return

        if method == "GET" and route_path == "/api/v1/files/list":
            root_id = (query.get("root", query.get("root_id", ["inbox"]))[0] or "inbox").strip()
            rel_path = (query.get("path", query.get("rel_path", [""]))[0] or "").strip()
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                _, _, roots_map, _ = self.state.transfer_manager._discover_env_and_roots(None)
                if root_id not in roots_map:
                    raise SafetyViolationError("That folder was not found on the handheld.")
                rmeta = roots_map[root_id]
                segs = _parse_relative_segments(rel_path, allow_empty=True, label="directory segment")
                target_dir = Path(_validate_target_within_root(_join_root_subpath(rmeta["path"], *segs), rmeta["path"]))
                entries: list[dict[str, Any]] = []
                if target_dir.is_dir() and not target_dir.is_symlink():
                    for item in sorted(target_dir.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                        if item.is_symlink():
                            continue
                        st = item.stat()
                        rel_item = "/".join([*segs, item.name])
                        entries.append(
                            {
                                "name": item.name,
                                "is_dir": item.is_dir(),
                                "size_bytes": 0 if item.is_dir() else int(st.st_size),
                                "modified_at": epoch_to_local_iso(st.st_mtime),
                                "rel_path": rel_item,
                            }
                        )
                raw_list = {
                    "ok": True,
                    "root_id": root_id,
                    "writable": bool(rmeta["writable"]),
                    "root_path": rmeta["path"],
                    "path": str(target_dir),
                    "rel_path": "/".join(segs),
                    "exists": target_dir.is_dir(),
                    "entries": entries,
                }
            else:
                raw_list = list_remote_directory(
                    tx,
                    root_id=root_id,
                    rel_path=rel_path,
                    preferred_data_root=data_root,
                )
            self._send_json(
                HTTPStatus.OK,
                _normalize_file_list_for_mobile_contract(raw_list, root_id=root_id),
            )
            return

        if method == "POST" and route_path == "/api/v1/transfers/uploads":
            body = self._parse_json_body(raw_body)
            overwrite = bool(body.get("overwrite", False))
            _require_confirmation(client)
            tx, data_root = self._require_live_transport(handheld_id, probe=False)
            with self.state.lock_manager.acquire("transfers.upload_init", holder=self._holder_label(client)):
                out = self.state.transfer_manager.init_upload(
                    root=str(body.get("root") or ""),
                    rel_path=str(body.get("rel_path") or ""),
                    total_bytes=int(body.get("total_bytes") if body.get("total_bytes") is not None else -1),
                    sha256=str(body.get("sha256") or ""),
                    chunk_size=body.get("chunk_size"),
                    overwrite=overwrite,
                    idempotency_key=str(body.get("idempotency_key") or ""),
                    transport_override=tx,
                    preferred_data_root=data_root,
                )
            self._send_json(HTTPStatus.OK, out)
            return

        up_status_match = re.fullmatch(r"/api/v1/transfers/uploads/(up_[0-9a-f]{24})", route_path)
        if method == "GET" and up_status_match is not None:
            st = self.state.transfer_manager.get_status(up_status_match.group(1))
            self._send_json(HTTPStatus.OK, st)
            return

        up_done_match = re.fullmatch(r"/api/v1/transfers/uploads/(up_[0-9a-f]{24})/complete", route_path)
        if method == "POST" and up_done_match is not None:
            tx, data_root = self._require_live_transport(handheld_id, probe=False)
            with self.state.lock_manager.acquire("transfers.upload_complete", holder=self._holder_label(client)):
                done = self.state.transfer_manager.complete_upload(
                    up_done_match.group(1),
                    transport_override=tx,
                    preferred_data_root=data_root,
                )
            self.state.invalidate_cache()
            self.state.record_audit(self._holder_label(client), "transfers.upload_complete", "ok")
            self._send_json(HTTPStatus.OK, done)
            return

        if method == "GET" and route_path == "/api/v1/transfers/downloads":
            root_id = (query.get("root", query.get("root_id", [""]))[0] or "").strip()
            rel_path = (query.get("path", query.get("rel_path", [""]))[0] or "").strip()
            range_hdr = self.headers.get("Range")
            tx, data_root = self._require_live_transport(handheld_id, probe=False)
            plan = self.state.transfer_manager.prepare_download(
                root=root_id,
                rel_path=rel_path,
                range_header=range_hdr,
                transport_override=tx,
                preferred_data_root=data_root,
            )
            self.close_connection = True
            self.send_response(plan.status)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(plan.content_length))
            self.send_header("Connection", "close")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("X-File-Sha256", plan.file_sha256)
            self.send_header("Content-Disposition", content_disposition(plan.filename))
            if plan.content_range is not None:
                self.send_header("Content-Range", plan.content_range)
            self._send_security_headers()
            self.end_headers()
            for chunk in plan.iter_chunks():
                self._write_bytes(chunk)
            return

        if method == "POST" and route_path == "/api/v1/bridge/stage-push":
            self._handle_bridge_stage_push(raw_body=raw_body, client=client, handheld_id=handheld_id)
            return

        # ---- Saves & Snapshots ----
        if method == "GET" and route_path == "/api/v1/saves/snapshots":
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                raw_snaps = {
                    "ok": True,
                    "backup_dir": "D:\\AllyCompanion\\Saves",
                    "snapshots": [
                        {
                            "snapshot_id": "EmuDeckSaves_20261221_120000.zip",
                            "kind": "emudeck_zip",
                            "created_at": _now_local_iso(),
                            "size_bytes": 1024 * 128,
                            "game_count": 2,
                            "file_count": 6,
                            "games": ["Stardew Valley", "EmuDeck Saves"],
                            "sha256": hashlib.sha256(b"ally-demo-snapshot").hexdigest(),
                        }
                    ],
                }
            else:
                raw_snaps = list_save_snapshots(tx, preferred_data_root=data_root)
            self._send_json(HTTPStatus.OK, _normalize_save_snapshots_for_mobile_contract(raw_snaps))
            return

        if method == "POST" and route_path == "/api/v1/saves/backup":
            body = self._parse_json_body(raw_body)
            dry_run = bool(body.get("dry_run", True))
            idem_key = str(body.get("idempotency_key") or "")
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                if dry_run:
                    self._send_json(
                        HTTPStatus.OK,
                        _enrich_save_backup_preview(
                            {
                                "ok": True,
                                "dry_run": True,
                                "engine": "native_folders",
                                "backup_dir": "D:\\AllyCompanion\\Saves",
                                "games_summary": {
                                    "total_games": 2,
                                    "total_bytes": 131072,
                                    "games": [
                                        {"name": "Stardew Valley", "files": 4, "bytes": 65536},
                                        {"name": "EmuDeck Saves", "files": 2, "bytes": 65536},
                                    ],
                                },
                            }
                        ),
                    )
                    return
                self._submit_tracked_job(
                    client=client,
                    job_type="saves.backup",
                    idempotency_key=idem_key,
                    fn=lambda rep: {"ok": True, "dry_run": False, "snapshot_id": "DemoSaves.zip"},
                )
                return

            if dry_run:
                found = self._find_saves_to_back_up(tx, data_root, handheld_id)
                shown = without_left_out(found, self.state.left_out_saves(handheld_id))
                self._send_json(HTTPStatus.OK, _enrich_save_backup_preview(shown))
                return

            def _backup_job(rep: ProgressReporter) -> dict[str, Any]:
                rep.update(stage="scanning", message="Looking through your saves")
                # The preview a moment ago already listed them, and listing takes most of a minute.
                found = self.state.recent_save_list(handheld_id) or self._find_saves_to_back_up(tx, data_root, handheld_id)
                out = back_up_found(
                    tx,
                    found,
                    skip=self.state.left_out_saves(handheld_id),
                    preferred_data_root=data_root,
                    progress=rep,
                )
                skipped = out.get("skipped_files") or []
                saved = out.get("snapshot_id") or out.get("emudeck") or out.get("engine") == "ludusavi"
                if out.get("games_saved") and not out.get("ok", True):
                    rep.update(message=str(out.get("error") or "Some saves could not be backed up."))
                elif skipped and saved:
                    # The archive exists, so the job completes; its result keeps ok=false and the skipped list.
                    rep.update(message=str(out.get("error") or f"{len(skipped)} file(s) could not be saved."))
                elif not out.get("ok", True):
                    raise SafetyViolationError(str(out.get("error") or "The saves could not be backed up."))
                return out

            self._submit_tracked_job(
                client=client,
                job_type="saves.backup",
                idempotency_key=idem_key,
                fn=_backup_job,
            )
            return

        if method == "POST" and route_path == "/api/v1/saves/restore":
            body = self._parse_json_body(raw_body)
            snapshot_id = str(body.get("snapshot_id") or "").strip()
            dry_run = bool(body.get("dry_run", True))
            idem_key = str(body.get("idempotency_key") or "")
            if not dry_run:
                _require_confirmation(client)
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                validate_single_folder_name(snapshot_id, "snapshot ID")
                if dry_run:
                    self._send_json(
                        HTTPStatus.OK,
                        _enrich_save_restore_preview(
                            {
                                "ok": True,
                                "dry_run": True,
                                "snapshot_id": snapshot_id,
                                "total_files": 4,
                                "total_bytes": 131072,
                                "targets": [{"label": "Stardew Valley", "files": 4}],
                            },
                            snapshot_id=snapshot_id,
                        ),
                    )
                    return
                self._submit_tracked_job(
                    client=client,
                    job_type="saves.restore",
                    idempotency_key=idem_key,
                    fn=lambda rep: {"ok": True, "dry_run": False, "snapshot_id": snapshot_id},
                )
                return

            preview = preview_or_restore_save_snapshot(
                tx,
                snapshot_id=snapshot_id,
                dry_run=True,
                preferred_data_root=data_root,
            )
            if not preview.get("ok", True):
                raise SafetyViolationError(str(preview.get("error") or "This backup could not be checked."))
            if dry_run:
                self._send_json(
                    HTTPStatus.OK,
                    _enrich_save_restore_preview(preview, snapshot_id=snapshot_id),
                )
                return

            def _restore_job(rep: ProgressReporter) -> dict[str, Any]:
                rep.update(pct=20.0, stage="pre_restore_backup", message="Copying the saves you have now")
                out = preview_or_restore_save_snapshot(
                    tx,
                    snapshot_id=snapshot_id,
                    dry_run=False,
                    preferred_data_root=data_root,
                )
                if not out.get("ok", True):
                    raise SafetyViolationError(str(out.get("error") or "The saves could not be restored."))
                return out

            self._submit_tracked_job(
                client=client,
                job_type="saves.restore",
                idempotency_key=idem_key,
                fn=_restore_job,
            )
            return

        # ---- Mods ----
        if method == "GET" and route_path == "/api/v1/mods/games":
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            with self.state.config_lock:
                excluded_list = list(self.state.config.excluded_games or [])
                custom_targets = list(self.state.config.custom_mod_targets or [])
            if tx is None:
                snap = _demo_snapshot()
                raw_mods_games = {
                    "active": snap["games"],
                    "excluded": snap["excluded"],
                    "total_scanned": len(snap["games"]) + len(snap["excluded"]),
                }
            else:
                raw_mods_games = discover_moddable_games(
                    tx,
                    user_excluded=excluded_list,
                    preferred_data_root=data_root,
                    custom_targets=custom_targets,
                )
            self._send_json(
                HTTPStatus.OK,
                _normalize_mods_games_for_mobile_contract(raw_mods_games),
            )
            return

        if method == "POST" and route_path in ("/api/v1/mods/exclude", "/api/v1/mods/unexclude"):
            from ..sync import record_local_mutation

            body = self._parse_json_body(raw_body)
            target_name = str(body.get("name") or "").strip()
            if not target_name:
                raise ApiError("SAFETY_VIOLATION", "Game name or ID is required.", status=400)
            is_exclude = route_path.endswith("/exclude")
            with edit_config(self.state.config_lock, lambda: self.state.config):
                cur = [x for x in (self.state.config.excluded_games or []) if x.strip()]
                low_map = {x.lower(): x for x in cur}
                if is_exclude:
                    low_map[target_name.lower()] = target_name
                else:
                    low_map.pop(target_name.lower(), None)
                self.state.config.excluded_games = list(low_map.values())
                should_persist = (
                    (
                        not self.state.demo_mode
                        and (
                            self.state.config.resolved_mode() == "local_handheld"
                            or bool(self.state.config.host.strip())
                        )
                    )
                    or bool(os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip())
                )
                if should_persist:
                    record_local_mutation(
                        self.state.config,
                        excluded_game_changes={target_name: is_exclude},
                        activity_action="mod_exclude" if is_exclude else "mod_unexclude",
                        activity_summary=(
                            f"Excluded {target_name} from modding via Mobile Companion"
                            if is_exclude
                            else f"Restored {target_name} to modding list via Mobile Companion"
                        ),
                    )
                else:
                    save_config(self.state.config)
            self.state.invalidate_cache()
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "excluded_games": list(self.state.config.excluded_games or [])},
            )
            return

        if method == "GET" and route_path == "/api/v1/mods/catalog":
            game_id = (query.get("game_id", [""])[0] or "").strip()
            adapter = (query.get("adapter", [""])[0] or "").strip()
            q_str = (query.get("q", [""])[0] or "").strip()
            live = query.get("live", ["0"])[0] == "1"
            game_name = steam_id = ""
            if game_id:
                tx, data_root = self._require_live_transport(handheld_id, probe=False)
                live = live and tx is not None
                with contextlib.suppress(ApiError):
                    g_obj = self._resolve_mod_game(tx, data_root, game_id)
                    adapter = adapter or str(g_obj.get("adapter") or "generic")
                    game_name, steam_id = str(g_obj.get("name") or ""), steam_id_of(g_obj)
            found = search_mods(adapter, game_name, q_str[:200], online=live, steam_id=steam_id)
            with_nexus = query.get("nexus", ["0"])[0] == "1"
            norm_items = _normalize_catalog_items_for_mobile_contract(
                _phone_mod_rows(found["results"], with_nexus=with_nexus)
            )
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "items": norm_items, "results": norm_items, "unreachable": found["unreachable"]},
            )
            return

        mod_rb_match = re.fullmatch(r"/api/v1/mods/backups/([^/]+)/rollback", route_path)
        if method == "POST" and mod_rb_match is not None:
            backup_id = urllib.parse.unquote(mod_rb_match.group(1)).strip()
            body = self._parse_json_body(raw_body)
            dry_run = bool(body.get("dry_run", False))
            if not dry_run:
                _require_confirmation(client)
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                validate_single_folder_name(backup_id, "backup ID")
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "dry_run": dry_run, "backup_id": backup_id, "restored_count": 1},
                )
                return
            if dry_run:
                out = rollback_mod_backup_via_transport(
                    tx,
                    backup_id=backup_id,
                    dry_run=True,
                    preferred_data_root=data_root,
                )
                self._send_json(HTTPStatus.OK, out)
                return
            listed = list_mod_backups(tx, preferred_data_root=data_root).get("backups") or []
            changed = next((b for b in listed if b.get("backup_id") == backup_id), {})
            self._back_up_before_mods(client, tx, data_root, str(changed.get("game_name") or ""))
            with self.state.lock_manager.acquire("mods.rollback", holder=self._holder_label(client)):
                out = rollback_mod_backup_via_transport(
                    tx,
                    backup_id=backup_id,
                    dry_run=False,
                    preferred_data_root=data_root,
                )
            self.state.invalidate_cache()
            self.state.record_audit(self._holder_label(client), "mods.rollback", "ok")
            self._send_json(HTTPStatus.OK, out)
            return

        mod_game_match = re.fullmatch(r"/api/v1/mods/games/([^/]+)(?:/(toggle|remove|install|updates))?", route_path)
        if mod_game_match is not None:
            game_id = mod_game_match.group(1)
            sub_action = mod_game_match.group(2) or ""
            self._handle_mod_game_route(
                method=method,
                game_id=game_id,
                sub_action=sub_action,
                raw_body=raw_body,
                client=client,
                handheld_id=handheld_id,
            )
            return

        # ---- Presets, Power, Streaming & Agent Shutdown ----
        if method == "GET" and route_path == "/api/v1/presets":
            tx, _ = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                snap = _demo_snapshot()
                raw_presets = {
                    "current": snap["presets_current"],
                    **snap["presets_current"],
                }
            else:
                raw_presets = inspect_presets(tx)
            self._send_json(
                HTTPStatus.OK,
                _normalize_presets_status_for_mobile_contract(raw_presets),
            )
            return

        if method == "POST" and route_path == "/api/v1/presets/apply":
            body = self._parse_json_body(raw_body)
            preset_id = str(body.get("preset_id") or "").strip()
            dry_run = bool(body.get("dry_run", True))
            if not dry_run:
                _require_confirmation(client)
            tx, _ = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                if preset_id not in (*PRESET_DEFINITIONS.keys(), "restore_windows_defaults", "wifi_no_power_save"):
                    raise ApiError("SAFETY_VIOLATION", f"Unknown preset: {preset_id!r}", status=400)
                self._send_json(
                    HTTPStatus.OK,
                    _enrich_preset_apply_response(
                        {"ok": True, "summary": f"Demo preset {preset_id}"},
                        preset_id=preset_id,
                        dry_run=dry_run,
                    ),
                )
                return
            live_is_admin: bool | None = None
            try:
                if dry_run:
                    res = apply_preset(tx, preset_id, dry_run=True)
                    preset_meta = PRESET_DEFINITIONS.get(preset_id, {})
                    needs_admin = bool(
                        res.get("requires_admin")
                        if res.get("requires_admin") is not None
                        else preset_meta.get("requires_admin", preset_id == "restore_windows_defaults")
                    )
                    if res.get("is_admin") is not None:
                        live_is_admin = bool(res["is_admin"])
                    elif needs_admin and not res.get("deprecated"):
                        with contextlib.suppress(Exception):
                            live_is_admin = bool(inspect_presets(tx).get("is_admin", False))
                else:
                    with self.state.lock_manager.acquire("presets.apply", holder=self._holder_label(client)):
                        res = apply_preset(tx, preset_id, dry_run=False)
            except ValueError as exc:
                raise ApiError("SAFETY_VIOLATION", str(exc), status=400) from exc

            if not dry_run and res.get("ok") is False and not res.get("deprecated"):
                out_text = str(res.get("output") or "")
                low_out = out_text.lower()
                if any(
                    tok in low_out
                    for tok in (
                        "administrator permission",
                        "requires administrator",
                        "administrator privilege",
                        "as administrator",
                    )
                ):
                    raise ApiError("ADMIN_REQUIRED", out_text, status=HTTPStatus.FORBIDDEN)
                raise ApiError("SAFETY_VIOLATION", out_text or "The setting could not be changed.", status=400)

            if not dry_run:
                self.state.invalidate_cache()
                self.state.record_audit(self._holder_label(client), f"presets.{preset_id}", "ok")
            self._send_json(
                HTTPStatus.OK,
                _enrich_preset_apply_response(
                    res,
                    preset_id=preset_id,
                    dry_run=dry_run,
                    is_admin=live_is_admin,
                ),
            )
            return

        if method == "POST" and route_path == "/api/v1/power/action":
            body = self._parse_json_body(raw_body)
            action = str(body.get("action") or "").strip().lower()
            dry_run = bool(body.get("dry_run", True))
            confirm_disconnect = bool(body.get("confirm_disconnect", False))
            if action not in POWER_ACTIONS:
                raise ApiError(
                    "SAFETY_VIOLATION",
                    f"Unsupported power action {action!r}. Allowed: {', '.join(POWER_ACTIONS)}.",
                    status=400,
                )
            warn_msg = (
                "The handheld will be away for a minute while it restarts."
                if action == "restart"
                else "The phone cannot reach the handheld again until you press its power button."
            )
            if dry_run:
                active_lock = self.state.lock_manager.current_lock()
                eff_warn = (
                    "The handheld is busy with another task. Wait until it is done."
                    if active_lock is not None
                    else warn_msg
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "dry_run": True,
                        "action": action,
                        "can_proceed": active_lock is None,
                        "active_lock": active_lock,
                        "will_disconnect": True,
                        "delay_seconds": self.state.power_delay_seconds,
                        "scheduled_in_ms": 0,
                        "warning": eff_warn,
                        "disconnect_warning": eff_warn,
                    },
                )
                return

            _require_confirmation(client)
            if not confirm_disconnect:
                raise ApiError(
                    "SAFETY_VIOLATION",
                    "confirm_disconnect=true is required before putting the handheld into sleep, hibernate, or restart.",
                    status=400,
                )

            tx, _ = self._require_live_transport(handheld_id, probe=True)
            delay_s = max(0.05, float(self.state.power_delay_seconds))
            holder = self._holder_label(client)
            power_tx = None if self.state.demo_mode else tx
            local_device = getattr(power_tx, "mode_name", "") == LocalWindowsTransport.mode_name

            def _power_worker(reporter: ProgressReporter) -> dict[str, Any]:
                try:
                    res = run_power_action(
                        reporter,
                        power_tx,
                        action,
                        delay_seconds=delay_s,
                        local_device=local_device,
                        hook=self.state.power_action_hook,
                    )
                except Exception as exc:
                    self.state.record_audit(holder, f"power.{action}", f"failed:{exc}")
                    raise
                finally:
                    self.state.invalidate_cache()
                self.state.record_audit(holder, f"power.{action}", "ok", summary=res["message"])
                return res

            if power_tx is not None and self.state.lock_manager.current_lock() is None:
                check_power_action_allowed(power_tx, action)
            # submit() takes the operation lock and the job keeps it until the outcome is known.
            power_job = self.state.job_manager.submit(
                f"power.{action}",
                _power_worker,
                holder=holder,
                lock_manager=self.state.lock_manager,
            )
            self.state.record_audit(holder, f"power.{action}", "scheduled")
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "dry_run": False,
                    "action": action,
                    "scheduled_in_seconds": delay_s,
                    "scheduled_in_ms": round(delay_s * 1000),
                    "will_disconnect": True,
                    "disconnect_warning": f"{warn_msg} Do not bag the handheld until you see that it is off.",
                    "outcome": "pending",
                    "job_id": power_job.job_id,
                    "job": power_job.to_dict(),
                },
            )
            return

        if method == "GET" and route_path == "/api/v1/streaming":
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                snap = _demo_snapshot()
                raw_streaming = {
                    "options": STREAMING_OPTIONS,
                    "detected": snap["streaming"]["detected"],
                    "preflight": {"moonlight_settings": {}, "moonlight_tips": []},
                    "emulation_roots": snap["streaming"]["emulation_roots"],
                }
            else:
                raw_streaming = inspect_streaming_and_emulation(tx, preferred_data_root=data_root)
            self._send_json(
                HTTPStatus.OK,
                _normalize_streaming_for_mobile_contract(raw_streaming),
            )
            return

        if method == "POST" and route_path == "/api/v1/streaming/launch":
            body = self._parse_json_body(raw_body)
            app_id = str(body.get("app_id") or "").strip().lower()
            dry_run = bool(body.get("dry_run", False))
            if app_id not in ALLOWED_STREAMING_LAUNCH_APPS:
                raise ApiError(
                    "SAFETY_VIOLATION",
                    f"Unsupported streaming app '{app_id}'. Allowed: {', '.join(ALLOWED_STREAMING_LAUNCH_APPS)}.",
                    status=400,
                )
            tx, _ = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                self._send_json(HTTPStatus.OK, {"ok": True, "app_id": app_id, "dry_run": dry_run, "mode": "demo"})
                return
            out = launch_streaming_app(tx, app_id, dry_run=dry_run)
            self.state.record_audit(self._holder_label(client), f"streaming.launch.{app_id}", "ok")
            self._send_json(HTTPStatus.OK, out)
            return

        if method == "POST" and route_path == "/api/v1/agent/shutdown":
            _require_confirmation(client)
            with self.state.lock_manager.acquire("agent.shutdown", holder=self._holder_label(client)):
                self.state.record_audit(self._holder_label(client), "agent.shutdown", "ok")
                self.state.shutdown_event.set()
                self._stop_server_soon()
            self._send_json(HTTPStatus.OK, {"ok": True, "shutting_down": True})
            return

        # ---- Jobs & SSE Events ----
        if method == "GET" and route_path == "/api/v1/jobs":
            jobs = []
            for j in self.state.job_manager.list_recent(25):
                jd = j.to_dict()
                jd["type"] = j.job_type
                jobs.append(jd)
            self._send_json(HTTPStatus.OK, {"ok": True, "jobs": jobs})
            return

        job_match = re.fullmatch(r"/api/v1/jobs/([0-9a-fA-F]{8,32})(?:/(cancel))?", route_path)
        if job_match is not None:
            job_id = job_match.group(1)
            is_cancel = job_match.group(2) == "cancel"
            rec = self.state.job_manager.get(job_id)
            if rec is None:
                raise ApiError("JOB_NOT_FOUND", f"Job not found: {job_id}", status=HTTPStatus.NOT_FOUND)
            if method == "GET" and not is_cancel:
                d = rec.to_dict()
                d["type"] = rec.job_type
                self._send_json(HTTPStatus.OK, d)
                return
            if method == "POST" and is_cancel:
                cancelled = self.state.job_manager.cancel(job_id)
                updated = self.state.job_manager.get(job_id)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "job_id": job_id,
                        "cancelled": cancelled,
                        "job": updated.to_dict() if updated else rec.to_dict(),
                    },
                )
                return

        if method == "GET" and route_path == "/api/v1/events":
            self._handle_sse_stream(query=query, client=client)
            return

        # ---- Capabilities, Battery, Hung Game Rescue, Media & Travel ----
        if method == "GET" and route_path == "/api/v1/capabilities":
            tx, _ = self._require_live_transport(handheld_id, probe=True)
            active_tls_dir = self.state.tls_identity.cert_path.parent
            active_dev_path = self.state.pairing_manager.devices_path
            out = inspect_capabilities(
                tx,
                self.state.config_snapshot(),
                snapshot=_demo_snapshot() if tx is None else None,
                tls_dir_override=active_tls_dir,
                devices_path_override=active_dev_path,
            )
            self._send_json(HTTPStatus.OK, out)
            return

        if method == "POST" and route_path == "/api/v1/capabilities/setup":
            from ..sync import capture_shared_settings, diff_shared_settings, record_local_mutation

            body = self._parse_json_body(raw_body)
            cap_id = str(body.get("capability_id") or "").strip().lower()
            act_id = str(body.get("action_id") or "").strip().lower()
            raw_params = body.get("params")
            if act_id not in UNCONFIRMED_SETUP_ACTIONS:
                _require_confirmation(client)
            tx, _ = self._require_live_transport(handheld_id, probe=True)

            def _run_setup(cfg: CompanionConfig) -> dict[str, Any]:
                shared_before = capture_shared_settings(cfg)
                active_tls_dir = self.state.tls_identity.cert_path.parent
                active_dev_path = self.state.pairing_manager.devices_path
                try:
                    out = run_capability_setup_action(
                        tx,
                        cfg,
                        capability_id=cap_id,
                        action_id=act_id,
                        params=raw_params,
                        tls_dir_override=active_tls_dir,
                        devices_path_override=active_dev_path,
                    )
                    if tx is None and isinstance(out, dict):
                        caps_demo = inspect_capabilities(
                            None,
                            cfg,
                            snapshot=_demo_snapshot(),
                            tls_dir_override=active_tls_dir,
                            devices_path_override=active_dev_path,
                        )
                        if cap_id in caps_demo.get("capabilities", {}):
                            out["updated_capability"] = caps_demo["capabilities"][cap_id]
                except NeedsHandheldError:
                    if tx is not None:
                        raise
                    caps_demo = inspect_capabilities(
                        None,
                        cfg,
                        snapshot=_demo_snapshot(),
                        tls_dir_override=active_tls_dir,
                        devices_path_override=active_dev_path,
                    )
                    out = {
                        "ok": True,
                        "capability_id": cap_id,
                        "action_id": act_id,
                        "message": f"Simulated {act_id} for {cap_id} in Preview Mode.",
                        "next_step": "Pair a live handheld to execute this setup action.",
                        "updated_capability": caps_demo["capabilities"][cap_id],
                    }

                should_persist = (
                    (
                        not self.state.demo_mode
                        and (
                            cfg.resolved_mode() == "local_handheld"
                            or bool(cfg.host.strip())
                        )
                    )
                    or bool(os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip())
                )
                shared_diff, upserted_targets = diff_shared_settings(cfg, shared_before)
                if should_persist and (shared_diff or upserted_targets):
                    record_local_mutation(
                        cfg,
                        shared_settings_changes=shared_diff or None,
                        custom_target_upserts=upserted_targets or None,
                        activity_action=f"capability_setup:{cap_id}.{act_id}",
                        activity_summary=str(out.get("message") or f"Configured {cap_id}"),
                    )
                elif should_persist:
                    save_config(cfg)
                return out

            with self.state.lock_manager.acquire("capabilities.setup", holder=self._holder_label(client)):
                out = update_shared_config(self.state.config_lock, lambda: self.state.config, _run_setup)
            self.state.invalidate_cache()
            self.state.record_audit(self._holder_label(client), f"capabilities.{cap_id}.{act_id}", "ok")
            self._send_json(HTTPStatus.OK, out)
            if cap_id == "phone_companion" and act_id == "disable_phone_companion":
                self.state.shutdown_event.set()
                self._stop_server_soon()
            return

        if method == "GET" and route_path == "/api/v1/battery":
            tx, _ = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                out = demo_battery(84, _now_local_iso())
            else:
                out = get_battery_and_sleep_diagnostics(tx)
                if not out.get("ok", True):
                    raise SafetyViolationError(
                        str(out.get("error") or "Could not collect battery and sleep diagnostics.")
                    )
            self._send_json(HTTPStatus.OK, out)
            return

        if method == "GET" and route_path == "/api/v1/rescue/processes":
            tx, _ = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                out = demo_processes(_now_local_iso())
            else:
                out = list_closable_games_and_launchers(tx)
                if not out.get("ok", True):
                    raise SafetyViolationError(
                        str(out.get("error") or "Could not inspect running games and launchers.")
                    )
            self._send_json(HTTPStatus.OK, out)
            return

        if method == "POST" and route_path == "/api/v1/rescue/close":
            _require_confirmation(client)
            body = self._parse_json_body(raw_body)
            raw_pid = body.get("pid")
            if isinstance(raw_pid, bool) or raw_pid is None:
                raise ApiError("SAFETY_VIOLATION", "Valid integer 'pid' is required.", status=400)
            try:
                pid_val = int(raw_pid)
            except (TypeError, ValueError) as exc:
                raise ApiError("SAFETY_VIOLATION", "Valid integer 'pid' is required.", status=400) from exc
            proc_name = str(body.get("process_name") or "").strip()
            force_val = bool(body.get("force", False))
            blocked, reason = is_protected_process(
                pid=pid_val,
                process_name=proc_name,
                require_verified_path=False,
            )
            if blocked:
                raise SafetyViolationError(reason)

            with self.state.lock_manager.acquire("rescue.close", holder=self._holder_label(client)):
                tx, _ = self._require_live_transport(handheld_id, probe=True)
                if tx is None:
                    out = {
                        "ok": True,
                        "closed": True,
                        "already_exited": False,
                        "forced": force_val,
                        "graceful_attempted": not force_val,
                        "method": "forced" if force_val else "graceful",
                        "pid": pid_val,
                        "process_name": proc_name,
                        "exe_path": "",
                        "completed_at": _now_local_iso(),
                    }
                else:
                    out = close_hung_application(
                        tx,
                        pid=pid_val,
                        process_name=proc_name,
                        force=force_val,
                    )
                    if out.get("still_running"):
                        raise ApiError(
                            "SAFETY_VIOLATION",
                            str(out.get("error") or f"{proc_name!r} is still running."),
                            status=HTTPStatus.CONFLICT,
                            details={"still_running": True, "can_force": not force_val},
                        )
                    if not out.get("ok", True):
                        raise SafetyViolationError(
                            str(out.get("error") or f"Could not close {proc_name!r} (PID {pid_val}).")
                        )
            self.state.record_audit(
                self._holder_label(client),
                "rescue.close",
                "ok",
                summary=f"Closed {proc_name} (PID {pid_val})",
            )
            self._send_json(HTTPStatus.OK, out)
            return

        if method == "GET" and route_path == "/api/v1/media":
            raw_lim = (query.get("limit", ["60"])[0] or "60").strip()
            try:
                eff_lim = max(1, min(1000, int(raw_lim)))
            except ValueError:
                eff_lim = 60
            kind = (query.get("kind", ["all"])[0] or "all").strip()
            norm_k = _normalize_media_kind(kind)
            tx, _ = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                demo_items = [
                    {
                        "media_id": "med_0123456789abcdef0123",
                        "source": "steam",
                        "source_label": "Steam Screenshots",
                        "game_name": "Stardew Valley",
                        "appid": "413150",
                        "title": "Stardew Valley",
                        "export_folder": "Stardew Valley",
                        "filename": "20261221193000_1.png",
                        "kind": "screenshot",
                        "extension": ".png",
                        "mime_type": "image/png",
                        "size_bytes": 3420160,
                        "captured_at": _now_local_iso(),
                    }
                ]
                if norm_k != "all":
                    demo_items = [it for it in demo_items if it["kind"] == norm_k]
                demo_items = demo_items[:eff_lim]
                out = {
                    "ok": True,
                    "kind": norm_k,
                    "limit": eff_lim,
                    "total_count": len(demo_items),
                    "total_bytes": sum(it["size_bytes"] for it in demo_items),
                    "screenshot_count": sum(1 for it in demo_items if it["kind"] == "screenshot"),
                    "clip_count": sum(1 for it in demo_items if it["kind"] == "clip"),
                    "by_source": {
                        "steam": {
                            "count": len(demo_items),
                            "bytes": sum(it["size_bytes"] for it in demo_items),
                        }
                    } if demo_items else {},
                    "sources": [
                        {
                            "source": "steam",
                            "label": "Steam — Stardew Valley",
                            "game_name": "Stardew Valley",
                            "appid": "413150",
                        }
                    ],
                    "items": demo_items,
                }
            else:
                out = list_handheld_media(
                    tx,
                    limit=eff_lim,
                    kind=norm_k,
                    include_remote_paths=False,
                )
            self._send_json(HTTPStatus.OK, out)
            return

        if method == "GET" and route_path == "/api/v1/travel":
            tx, data_root = self._require_live_transport(handheld_id, probe=True)
            if tx is None:
                out = demo_travel(84, _demo_snapshot()["environment"]["volumes"])
            else:
                if handheld_id or data_root:
                    travel_cfg: Any = {"data_root": data_root}
                else:
                    travel_cfg = self.state.config_snapshot()
                out = run_travel_readiness_check(tx, travel_cfg)
            self._send_json(HTTPStatus.OK, out)
            return

        raise ApiError(
            "SAFETY_VIOLATION",
            f"No /api/v1 handler matches {method} {route_path}.",
            status=HTTPStatus.NOT_FOUND,
        )

    def _handle_resume_sd_restore(
        self,
        *,
        raw_body: bytes,
        client: AuthenticatedClient,
        handheld_id: str | None,
    ) -> None:
        body = self._parse_json_body(raw_body)
        letter = assert_safe_drive_letter(str(body.get("drive_letter") or body.get("drive") or "D"))
        staging_path = str(body.get("staging_path") or "")
        keep_backup = bool(body.get("keep_staging_backup", False))
        dry_run = bool(body.get("dry_run", True))
        if not dry_run:
            _require_confirmation(client)
        tx, _ = self._require_live_transport(handheld_id, probe=True)
        if tx is None:
            raise SafetyViolationError("Preview Mode has no unfinished conversion.")
        if dry_run:
            self._send_json(
                HTTPStatus.OK,
                sd_formatter.preview_or_resume_sd_restore(
                    tx, drive_letter=letter, staging_path=staging_path, dry_run=True
                ),
            )
            return
        self._submit_tracked_job(
            client=client,
            job_type="storage.resume_sd_restore",
            idempotency_key=str(body.get("idempotency_key") or ""),
            fn=lambda rep: run_sd_resume(
                rep, tx, letter, staging_path=staging_path, keep_staging_backup=keep_backup
            ),
        )

    def _handle_migrate_sd_ntfs(
        self,
        *,
        raw_body: bytes,
        client: AuthenticatedClient,
        handheld_id: str | None,
    ) -> None:
        body = self._parse_json_body(raw_body)
        sd_drive = assert_safe_drive_letter(str(body.get("drive_letter") or body.get("drive") or "D"))
        staging_target = str(body.get("staging_target") or "").strip().lower()
        if staging_target == "pc_bridge":
            raise ApiError(
                "SAFETY_VIOLATION",
                "The backup has to be on a drive of the handheld, such as C:.",
                status=400,
            )

        if staging_target and staging_target not in ("internal_ssd", "external_drive"):
            raise SafetyViolationError(f"Unsupported staging_target: {staging_target!r}")

        raw_stg = str(body.get("staging_drive_letter") or body.get("staging_drive") or "").strip()
        if staging_target == "external_drive":
            if not raw_stg:
                raise SafetyViolationError(
                    "An explicit external staging_drive (for example E:) is required when staging_target is 'external_drive'."
                )
            staging_drive = assert_safe_drive_letter(raw_stg)
            if staging_drive == "C":
                raise SafetyViolationError(
                    "Internal OS drive C: cannot be used when staging_target is 'external_drive'; choose an external drive letter."
                )
        elif raw_stg:
            staging_drive = assert_safe_drive_letter(raw_stg)
        elif staging_target == "internal_ssd":
            staging_drive = "C"
        else:
            staging_drive = ""
        raw_label = str(body.get("volume_label") or body.get("label") or "AllySD").strip()
        clean_label = re.sub(r"[^A-Za-z0-9_-]+", "", raw_label)[:32] or "AllySD"
        dry_run = bool(body.get("dry_run", True))
        idem_key = str(body.get("idempotency_key") or "")
        confirm_tok = str(body.get("confirm_token") or "").strip()
        expected_confirm = f"FORMAT-{sd_drive}-TO-NTFS"

        if sd_drive == "C":
            raise SafetyViolationError("C: holds Windows, so it cannot be converted.")
        if staging_drive and sd_drive == staging_drive:
            raise SafetyViolationError("The backup cannot be on the card itself. Choose another drive.")
        if not dry_run:
            _require_confirmation(client)
            if confirm_tok != expected_confirm:
                raise SafetyViolationError(
                    f"Confirmation token mismatch: expected {expected_confirm!r} before formatting {sd_drive}:."
                )

        tx, _ = self._require_live_transport(handheld_id, probe=True)

        # Synthetic preview/job strictly when running in demo_mode (tx is None); NEVER on a live transport.
        if tx is None:
            demo_stg = staging_drive or "C"
            if sd_drive == demo_stg:
                raise SafetyViolationError("The backup cannot be on the card itself. Choose another drive.")
            volumes = _demo_snapshot()["environment"]["volumes"]
            sd_vol = next((v for v in volumes if str(v.get("letter") or "").upper() == sd_drive), None)
            if sd_vol is None:
                raise SafetyViolationError(f"Target drive {sd_drive}: was not found.")
            stg_vol = next((v for v in volumes if str(v.get("letter") or "").upper() == demo_stg), None)
            if stg_vol is None:
                raise SafetyViolationError(f"Staging drive {demo_stg}: was not found.")

            cur_fs = str(sd_vol.get("fs") or "exFAT")
            sd_total = max(0, int(sd_vol.get("total_bytes") or 0))
            sd_free = max(0, int(sd_vol.get("free_bytes") or 0))
            used_bytes = max(0, sd_total - sd_free)
            stg_free = max(0, int(stg_vol.get("free_bytes") or 0))

            space = SpaceCheck(
                required_bytes=used_bytes,
                buffer_bytes=SAFETY_SPACE_BUFFER_BYTES,
                available_bytes=stg_free,
            )
            if not space.ok:
                need_gib = (space.required_bytes + space.buffer_bytes) / (1024**3)
                avail_gib = space.available_bytes / (1024**3)
                raise InsufficientSpaceError(
                    f"There is not enough free space on {demo_stg}: for the backup of {sd_drive}:. "
                    f"It needs {need_gib:.1f} GiB, and {avail_gib:.1f} GiB is free."
                )

            steps_list = [
                f"Copies your files from the card to {demo_stg}:",
                "Compares every copy with the card",
                f"Erases {sd_drive}: and formats it as NTFS",
                "Copies your files back, compares them again, and then removes the backup",
            ]
            preview_payload = _enrich_sd_ntfs_preview(
                {},
                sd_drive=sd_drive,
                cur_fs=cur_fs,
                clean_label=clean_label,
                staging_drive=demo_stg,
                staging_location=f"{demo_stg}:\\AllyCompanion_SD_Migration\\{sd_drive}_backup",
                used_files=max(1, int(used_bytes // (64 * 1024))) if used_bytes > 0 else 0,
                used_bytes=used_bytes,
                stg_free=stg_free,
                buffer_bytes=SAFETY_SPACE_BUFFER_BYTES,
                safety_steps=steps_list,
            )
            if dry_run:
                self._send_json(HTTPStatus.OK, preview_payload)
                return

            if cur_fs.upper() == "NTFS":
                raise SafetyViolationError(f"Drive {sd_drive}: is already formatted as NTFS.")

            def _demo_migrate_job(rep: ProgressReporter) -> dict[str, Any]:
                rep.update(pct=25.0, stage="staging_backup", message=f"Copying your files to {demo_stg}:")
                rep.update(pct=95.0, stage="verifying_parity", message="Checking your files on the card")
                return {
                    "ok": True,
                    "drive": sd_drive,
                    "previous_fs": cur_fs,
                    "filesystem": "NTFS",
                    "label": clean_label,
                    "migrated_bytes": used_bytes,
                }

            self._submit_tracked_job(
                client=client,
                job_type="storage.migrate_sd_ntfs",
                idempotency_key=idem_key,
                fn=_demo_migrate_job,
            )
            return

        # Live transport: unconditionally run full sd_formatter preflight & parity-backed 3-stage migrator.
        preview = sd_formatter.preview_or_migrate_sd_to_ntfs(
            tx,
            drive_letter=sd_drive,
            staging_drive_letter=staging_drive,
            new_volume_label=clean_label,
            dry_run=True,
            allow_preview_blockers=bool(dry_run),
        )
        space_chk = preview.get("space_check") if isinstance(preview.get("space_check"), dict) else {}
        eff_stg_letter = str(preview.get("staging_drive") or staging_drive or "C")
        enriched = _enrich_sd_ntfs_preview(
            preview,
            sd_drive=sd_drive,
            cur_fs=str(preview.get("source_fs") or "exFAT"),
            clean_label=clean_label,
            staging_drive=eff_stg_letter,
            staging_location=str(preview.get("staging_path") or f"{eff_stg_letter}:\\AllyCompanion_SD_Migration"),
            used_files=int(preview.get("used_files") or 0),
            used_bytes=int(preview.get("used_bytes") or 0),
            stg_free=int(space_chk.get("staging_free_bytes") or 0),
            buffer_bytes=int(space_chk.get("safety_buffer_bytes") or sd_formatter.DEFAULT_SD_STAGING_BUFFER_BYTES),
            safety_steps=list(preview.get("safety_steps") or []),
        )
        if dry_run:
            self._send_json(HTTPStatus.OK, enriched)
            return

        def _delegated_worker(reporter: ProgressReporter) -> Any:
            res = sd_formatter.preview_or_migrate_sd_to_ntfs(
                tx,
                drive_letter=sd_drive,
                staging_drive_letter=staging_drive,
                new_volume_label=clean_label,
                confirm_token=confirm_tok,
                dry_run=False,
                progress=reporter,
            )
            if not res.get("ok", True):
                raise SafetyViolationError(
                    str(res.get("error") or "The card could not be converted.")
                )
            return res

        self._submit_tracked_job(
            client=client,
            job_type="storage.migrate_sd_ntfs",
            idempotency_key=idem_key,
            fn=_delegated_worker,
        )

    def _handle_bridge_stage_push(
        self,
        *,
        raw_body: bytes,
        client: AuthenticatedClient,
        handheld_id: str | None,
    ) -> None:
        if self.state.role != "bridge":
            raise ApiError(
                "SAFETY_VIOLATION",
                "POST /api/v1/bridge/stage-push is only supported in PC Bridge mode (role='bridge').",
                status=400,
            )
        body = self._parse_json_body(raw_body)
        staged_rel = str(
            body.get("staged_rel_path")
            or body.get("staged_path")
            or body.get("staged_name")
            or ""
        ).strip()
        dest_root = str(body.get("dest_root") or "inbox").strip()
        dest_rel_dir = str(body.get("dest_rel_dir") or "").strip()
        overwrite = bool(body.get("overwrite", False))
        dry_run = bool(body.get("dry_run", False))
        idem_key = str(body.get("idempotency_key") or "")

        segments = _parse_relative_segments(staged_rel, allow_empty=False, label="staged file")
        staging_dir = self.state.get_bridge_staging_dir()
        staging_resolved = staging_dir.resolve()
        candidate = (staging_resolved / Path(*segments)).resolve()
        if candidate == staging_resolved or staging_resolved not in candidate.parents:
            raise SafetyViolationError("Staged file path escaped allowlisted bridge staging directory.")
        if not candidate.exists():
            raise TransferError("TRANSFER_NOT_FOUND", f"Staged file not found: {staged_rel}", status=404)
        if candidate.is_symlink() or not candidate.is_file():
            raise SafetyViolationError("Bridge stage-push requires a regular non-symlink file.")

        file_bytes = int(candidate.stat().st_size)
        file_sha = sha256_file(candidate).lower()

        if dry_run:
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "dry_run": True,
                    "staged_path": str(candidate),
                    "dest_root": dest_root,
                    "dest_rel_dir": dest_rel_dir,
                    "bytes": file_bytes,
                    "sha256": file_sha,
                },
            )
            return

        _require_confirmation(client)
        tx, data_root = self._require_live_transport(handheld_id, probe=True)
        if tx is None:
            self._submit_tracked_job(
                client=client,
                job_type="bridge.stage_push",
                idempotency_key=idem_key,
                fn=lambda rep: {
                    "ok": True,
                    "root_id": dest_root,
                    "bytes": file_bytes,
                    "sha256": file_sha,
                },
            )
            return

        def _push_worker(reporter: ProgressReporter) -> dict[str, Any]:
            reporter.update(
                pct=5.0,
                stage="transferring",
                message=f"Pushing {candidate.name} from PC Bridge to handheld ({dest_root})",
                bytes_done=0,
                bytes_total=file_bytes,
            )
            return send_file_to_handheld(
                tx,
                local_path=candidate,
                root_id=dest_root,
                rel_dir=dest_rel_dir,
                overwrite=overwrite,
                preferred_data_root=data_root,
                progress=reporter,
            )

        self._submit_tracked_job(
            client=client,
            job_type="bridge.stage_push",
            idempotency_key=idem_key,
            fn=_push_worker,
        )

    def _back_up_before_mods(
        self, client: AuthenticatedClient, tx: Any, data_root: str, game: str, install_dir: str = "", adapter: str = "generic",
        *, locked: bool = False,
    ) -> None:
        """Back up the saves first, if that is on. The phone cannot ask what to do when it fails, so then nothing changes."""
        cfg = self.state.config

        @contextlib.contextmanager
        def lock() -> Iterator[None]:
            mine = contextlib.nullcontext() if locked else self.state.lock_manager.acquire("saves.auto", holder=self._holder_label(client))
            with mine, device_operation(tx, "saves.auto"):
                yield

        try:
            auto_runs.before_mods(
                tx, game, mods=lambda: auto_runs.mods_in(tx, install_dir, adapter) if install_dir else None,
                known_names=[g["name"] for g in (load_scan(cfg)["scan"] or {}).get("games") or []],
                preferred_data_root=data_root, custom_emulation_root=cfg.custom_emulation_root or None, lock=lock,
            )
        except OperationLockedError:
            raise
        except (OSError, RuntimeError, ValueError) as exc:
            raise SafetyViolationError(
                f"{exc} No mod was changed. On the computer you can go on without a backup, or turn it off under Saves."
            ) from exc

    def _handle_mod_game_route(
        self,
        *,
        method: str,
        game_id: str,
        sub_action: str,
        raw_body: bytes,
        client: AuthenticatedClient,
        handheld_id: str | None,
    ) -> None:
        tx, data_root = self._require_live_transport(handheld_id, probe=(tx_needed := True))
        _ = tx_needed
        game = self._resolve_mod_game(tx, data_root, game_id)
        game_name = str(game.get("name") or game_id)
        install_dir = str(game.get("install_dir") or "")
        adapter = str(game.get("adapter") or "generic")

        if method == "GET" and not sub_action:
            if tx is None:
                self._send_json(
                    HTTPStatus.OK,
                    _normalize_mod_detail_for_mobile_contract(
                        game,
                        mod_dir=f"{install_dir}\\Mods",
                        mods=[{"name": "ContentPatcher", "enabled": True, "is_dir": True}],
                        backups=[],
                    ),
                )
                return
            mods_info = list_installed_mods(tx, install_dir=install_dir, adapter=adapter)
            backups_info = list_mod_backups(tx, preferred_data_root=data_root)
            all_baks = backups_info.get("backups") or []
            game_baks = [
                b for b in all_baks if not b.get("game_name") or b.get("game_name") == game_name
            ]
            self._send_json(
                HTTPStatus.OK,
                _normalize_mod_detail_for_mobile_contract(
                    game,
                    mod_dir=str(mods_info.get("mod_dir") or ""),
                    mods=list(mods_info.get("mods") or []),
                    backups=game_baks,
                ),
            )
            return

        if method == "POST" and sub_action == "toggle":
            body = self._parse_json_body(raw_body)
            mod_name = str(body.get("mod_name") or "").strip()
            action = str(body.get("action") or "").strip().lower()
            if action not in ("enable", "disable"):
                raise ApiError("SAFETY_VIOLATION", "action must be 'enable' or 'disable'.", status=400)
            _require_confirmation(client)
            if tx is None:
                validate_single_folder_name(mod_name, "mod name")
                self._send_json(HTTPStatus.OK, {"ok": True, "action": f"{action}d", "mod": mod_name})
                return
            self._back_up_before_mods(client, tx, data_root, game_name, install_dir, adapter)
            with self.state.lock_manager.acquire("mods.toggle", holder=self._holder_label(client)):
                out = toggle_or_remove_mod_via_transport(
                    tx,
                    game_name=game_name,
                    install_dir=install_dir,
                    adapter=adapter,
                    mod_name=mod_name,
                    action=action,
                    dry_run=False,
                    preferred_data_root=data_root,
                )
            self.state.invalidate_cache()
            self.state.record_audit(self._holder_label(client), f"mods.{action}", "ok")
            self._send_json(HTTPStatus.OK, out)
            return

        if method == "POST" and sub_action == "remove":
            body = self._parse_json_body(raw_body)
            mod_name = str(body.get("mod_name") or "").strip()
            dry_run = bool(body.get("dry_run", True))
            if not dry_run:
                _require_confirmation(client)
            if tx is None:
                validate_single_folder_name(mod_name, "mod name")
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "dry_run": dry_run, "action": "remove" if dry_run else "removed", "mod": mod_name},
                )
                return
            if dry_run:
                out = toggle_or_remove_mod_via_transport(
                    tx,
                    game_name=game_name,
                    install_dir=install_dir,
                    adapter=adapter,
                    mod_name=mod_name,
                    action="remove",
                    dry_run=True,
                    preferred_data_root=data_root,
                )
                self._send_json(HTTPStatus.OK, out)
                return
            self._back_up_before_mods(client, tx, data_root, game_name, install_dir, adapter)
            with self.state.lock_manager.acquire("mods.remove", holder=self._holder_label(client)):
                out = toggle_or_remove_mod_via_transport(
                    tx,
                    game_name=game_name,
                    install_dir=install_dir,
                    adapter=adapter,
                    mod_name=mod_name,
                    action="remove",
                    dry_run=False,
                    preferred_data_root=data_root,
                )
            self.state.invalidate_cache()
            self.state.record_audit(self._holder_label(client), "mods.remove", "ok")
            self._send_json(HTTPStatus.OK, out)
            return

        if method == "POST" and sub_action == "install":
            body = self._parse_json_body(raw_body)
            source = body.get("source") if isinstance(body.get("source"), dict) else {}
            src_type = str(source.get("type") or "upload").strip().lower()
            fomod_choices = body.get("fomod_choices") if isinstance(body.get("fomod_choices"), dict) else None
            dry_run = bool(body.get("dry_run", True))
            idem_key = str(body.get("idempotency_key") or "")
            if not dry_run:
                _require_confirmation(client)

            from_thunderstore = _THUNDERSTORE_DOWNLOAD.fullmatch(str(source.get("url") or "").strip())
            if src_type == "catalog" and from_thunderstore and tx is not None:
                self._install_from_thunderstore(
                    client, tx, game, from_thunderstore[1], from_thunderstore[2],
                    adapter=adapter, data_root=data_root, dry_run=dry_run, idem_key=idem_key,
                )
                return

            archive_path = self._resolve_mod_archive_source(
                source=source,
                src_type=src_type,
                tx=tx,
                data_root=data_root,
            )
            if tx is None:
                summary = inspect_mod_archive(archive_path)
                fomod_parsed = None
                if summary.get("has_fomod"):
                    fomod_parsed = parse_fomod_xml(read_fomod_xml_from_archive(archive_path))
                if dry_run:
                    norm_steps = _normalize_fomod_steps_for_mobile((fomod_parsed or {}).get("steps", []))
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "dry_run": True,
                            "archive_name": archive_path.name,
                            "game_id": str(game.get("id") or game_id),
                            "game_name": game_name,
                            "has_fomod": bool(summary["has_fomod"]),
                            "fomod": fomod_parsed,
                            "fomod_steps": norm_steps,
                            "file_count": summary["file_count"],
                            "total_bytes": summary["total_bytes"],
                            "will_overwrite": False,
                            "rollback_backup_guaranteed": True,
                        },
                    )
                    return
                self._submit_tracked_job(
                    client=client,
                    job_type="mods.install",
                    idempotency_key=idem_key,
                    fn=lambda rep: {"ok": True, "game_name": game_name, "installed_files": summary["file_count"]},
                )
                return

            preview = install_mod_via_transport(
                tx,
                archive_path,
                game_id=str(game.get("id") or game_id),
                game_name=game_name,
                install_dir=install_dir,
                adapter=adapter,
                fomod_selections=fomod_choices,
                dry_run=True,
                preferred_data_root=data_root,
            )
            preview["archive_name"] = archive_path.name
            preview["will_overwrite"] = bool(preview.get("will_overwrite", False))
            preview["rollback_backup_guaranteed"] = True
            preview["fomod_steps"] = _normalize_fomod_steps_for_mobile(
                (preview.get("fomod") or {}).get("steps", [])
            )
            if dry_run:
                self._send_json(HTTPStatus.OK, preview)
                return

            def _install_worker(reporter: ProgressReporter) -> dict[str, Any]:
                self._back_up_before_mods(client, tx, data_root, game_name, install_dir, adapter, locked=True)
                reporter.update(pct=15.0, stage="extracting", message=f"Installing mod into {game_name}")
                out_inst = install_mod_via_transport(
                    tx,
                    archive_path,
                    game_id=str(game.get("id") or game_id),
                    game_name=game_name,
                    install_dir=install_dir,
                    adapter=adapter,
                    fomod_selections=fomod_choices,
                    dry_run=False,
                    preferred_data_root=data_root,
                )
                if src_type == "upload" and out_inst.get("ok", True):
                    upload_id_done = str(source.get("upload_id") or "").strip()
                    up_rec = self.state.transfer_manager.get_completed_upload(upload_id_done)
                    if isinstance(up_rec, dict):
                        rel_norm_up = str(up_rec.get("rel_path") or "").replace("\\", "/").strip("/")
                        if str(up_rec.get("root") or "") == "inbox" and rel_norm_up.startswith("mod_uploads/"):
                            if bool(up_rec.get("is_local", True)):
                                up_p = Path(str(up_rec.get("path") or ""))
                                up_p.unlink(missing_ok=True)
                                with contextlib.suppress(OSError):
                                    up_p.parent.rmdir()
                            else:
                                c_str = str(up_rec.get("local_cache_path") or "").strip()
                                if c_str:
                                    c_p = Path(c_str)
                                    c_p.unlink(missing_ok=True)
                                    with contextlib.suppress(OSError):
                                        c_p.parent.rmdir()
                                rem_p = str(up_rec.get("path") or "").strip()
                                if rem_p and tx is not None:
                                    with contextlib.suppress(Exception):
                                        tx.run_python(
                                            f"import os\np={json.dumps(rem_p)}\n"
                                            "try:\n"
                                            " if os.path.isfile(p) and not os.path.islink(p): os.unlink(p)\n"
                                            " d=os.path.dirname(p)\n"
                                            " if os.path.isdir(d) and not os.listdir(d): os.rmdir(d)\n"
                                            "except OSError:\n pass\n",
                                            timeout=10,
                                        )
                return out_inst

            self._submit_tracked_job(
                client=client,
                job_type="mods.install",
                idempotency_key=idem_key,
                fn=_install_worker,
            )
            return

        if method == "POST" and sub_action == "updates":
            body = self._parse_json_body(raw_body)
            live = bool(body.get("live", False))
            mods_list: list[dict[str, Any]] = []
            if tx is not None:
                mods_list = list_installed_mods(tx, install_dir=install_dir, adapter=adapter).get("mods", [])
            updates: list[dict[str, Any]] = []
            if live and adapter == "smapi" and mods_list:
                smapi_queries: list[dict[str, str]] = []
                for m in mods_list:
                    if not isinstance(m, dict):
                        continue
                    uid = str(m.get("unique_id") or "").strip()
                    ver = str(m.get("version") or "").strip() or "0.0.1"
                    if not uid:
                        raw_name = str(m.get("name") or "").strip()
                        if "." in raw_name and " " not in raw_name:
                            uid = raw_name
                    if uid:
                        smapi_queries.append({"id": uid, "installedVersion": ver})
                if smapi_queries:
                    with contextlib.suppress(OSError):
                        updates = search_smapi_mods(smapi_queries)
            catalog = curated_loaders(normalize_mod_adapter(adapter), live=live)
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "game_id": str(game.get("id") or game_id),
                    "adapter": adapter,
                    "installed_count": len(mods_list),
                    "updates": updates,
                    "catalog_loaders": catalog,
                },
            )
            return

        raise ApiError("SAFETY_VIOLATION", f"Unsupported mod route: {method} {sub_action}", status=404)

    def _install_from_thunderstore(
        self,
        client: AuthenticatedClient,
        tx: HandheldTransport,
        game: dict[str, Any],
        owner: str,
        name: str,
        *,
        adapter: str,
        data_root: str,
        dry_run: bool,
        idem_key: str,
    ) -> None:
        """Preview or add a mod together with the mods it needs."""
        check_can_add(adapter, owner, name)
        game_name, install_dir = str(game.get("name") or "Game"), str(game.get("install_dir") or "")
        title = name.replace("_", " ")

        def fetch(package: dict[str, Any], on_progress: Callable[[int, int], None]) -> Path:
            # Kept between the preview and the install, so the phone does not wait for the same file twice.
            key = hashlib.sha256(package["url"].encode("utf-8")).hexdigest()[:24]
            slot = self.state.get_bridge_staging_dir() / ".ally_catalog_cache" / key
            ready = slot / f"{package['owner']}-{package['name']}.zip"
            if ready.is_file() and not ready.is_symlink():
                return ready
            slot.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=slot) as part:
                done = download_package(package, Path(part), max_bytes=MAX_CATALOG_ARCHIVE_BYTES, on_progress=on_progress)
                os.replace(done, ready)
            return ready

        def add(archive: Path, *, preview: bool) -> dict[str, Any]:
            return install_mod_via_transport(
                tx, archive, game_id=str(game.get("id") or ""), game_name=game_name, install_dir=install_dir,
                adapter=adapter, dry_run=preview, preferred_data_root=data_root,
            )

        listing = list_installed_mods(tx, install_dir=install_dir, adapter=adapter)
        packages, turned_off = mods_to_add(owner, name, listing)
        needed = [p["name"].replace("_", " ") for p in packages[:-1]]
        if dry_run:
            plans = [add(fetch(p, lambda _done, _total: None), preview=True) for p in packages]
            more = f" and {len(needed)} it needs" if needed else ""
            self._send_json(HTTPStatus.OK, {
                **plans[-1],
                "archive_name": f"{title}{more}",
                "also_adds": needed,
                "turned_off": turned_off,
                "fomod_steps": [],
                "file_count": sum(int(p.get("file_count") or 0) for p in plans),
                "total_bytes": sum(int(p.get("total_bytes") or 0) for p in plans),
                "will_overwrite": any(p.get("will_overwrite") for p in plans),
                "rollback_backup_guaranteed": True,
            })
            return

        def work(reporter: ProgressReporter) -> dict[str, Any]:
            added: list[str] = []
            self._back_up_before_mods(client, tx, data_root, game_name, install_dir, adapter, locked=True)
            for n, package in enumerate(packages):
                label, start = package["name"].replace("_", " "), 100.0 * n / len(packages)

                def show(done: int, total: int, label: str = label, start: float = start) -> None:
                    share = done / total if total else 0.0
                    reporter.update(pct=start + 50.0 * share / len(packages), message=f"Downloading {label}")

                try:
                    archive = fetch(package, show)
                    reporter.update(pct=start + 50.0 / len(packages), message=f"Adding {label}")
                    add(archive, preview=False)
                except Exception as exc:
                    if not added:
                        raise
                    raise SafetyViolationError(
                        f"{label} could not be added: {exc} These were added before it: {', '.join(added)}."
                    ) from exc
                added.append(label)
                shutil.rmtree(archive.parent, ignore_errors=True)
            return {"ok": True, "game_name": game_name, "added": added}

        self._submit_tracked_job(client=client, job_type="mods.install", idempotency_key=idem_key, fn=work)

    def _resolve_mod_archive_source(
        self,
        *,
        source: dict[str, Any],
        src_type: str,
        tx: HandheldTransport | None,
        data_root: str = "",
    ) -> Path:
        if src_type == "upload":
            upload_id = str(source.get("upload_id") or "").strip()
            rec = self.state.transfer_manager.get_completed_upload(upload_id)
            if rec is None:
                raise TransferError("TRANSFER_NOT_FOUND", "The file you sent is no longer there. Send it again.", status=404)
            if bool(rec.get("is_local", True)):
                p = Path(str(rec["path"]))
                if not p.is_file() or p.is_symlink():
                    raise TransferError("TRANSFER_NOT_FOUND", f"{p.name} is no longer there. Send it again.", status=404)
                return p
            cached_str = str(rec.get("local_cache_path") or "").strip()
            if cached_str:
                cached_p = Path(cached_str)
                if cached_p.is_file() and not cached_p.is_symlink():
                    return cached_p
            plan = self.state.transfer_manager.prepare_download(
                root=str(rec.get("root") or "inbox"),
                rel_path=str(rec.get("rel_path") or ""),
                transport_override=tx,
                preferred_data_root=data_root,
            )
            return plan.local_file

        if src_type == "inbox":
            rel_path = str(source.get("rel_path") or "").strip()
            segs = _parse_relative_segments(rel_path, allow_empty=False, label="inbox mod archive")
            _, _, roots_map, is_local = self.state.transfer_manager._discover_env_and_roots(
                tx,
                preferred_data_root=data_root,
            )
            if "inbox" not in roots_map:
                raise SafetyViolationError("Inbox root is unavailable for archive resolution.")
            if not is_local:
                plan = self.state.transfer_manager.prepare_download(
                    root="inbox",
                    rel_path="/".join(segs),
                    transport_override=tx,
                    preferred_data_root=data_root,
                )
                return plan.local_file
            inbox_root = roots_map["inbox"]["path"]
            resolved_str = _validate_target_within_root(
                _join_root_subpath(inbox_root, *segs),
                inbox_root,
            )
            p = Path(resolved_str)
            if not p.is_file() or p.is_symlink():
                raise TransferError("TRANSFER_NOT_FOUND", f"Inbox archive not found: {rel_path}", status=404)
            return p

        if src_type == "catalog":
            raw_url = str(source.get("url") or "").strip()
            parsed = urllib.parse.urlparse(raw_url)
            host = (parsed.hostname or "").lower()
            if parsed.scheme.lower() != "https" or not host or parsed.username or parsed.password:
                raise ApiError(
                    "SAFETY_VIOLATION",
                    "This mod's link is not secure, so it was not downloaded.",
                    status=400,
                )
            if not _catalog_host_allowed(host):
                raise ApiError(
                    "SAFETY_VIOLATION",
                    f"Mods cannot be added from {host}. Download the .zip there yourself, then add it from your phone.",
                    status=400,
                )

            cache_dir = self.state.get_bridge_staging_dir() / ".ally_catalog_cache"
            url_hash = hashlib.sha256(raw_url.encode("utf-8")).hexdigest()[:24]
            cache_slot = cache_dir / url_hash
            cache_slot.mkdir(parents=True, exist_ok=True)
            url_leaf = Path(urllib.parse.unquote(parsed.path)).name or "catalog_mod.zip"
            safe_leaf = re.sub(r"[^A-Za-z0-9._-]+", "_", url_leaf)[:80]
            if not safe_leaf.lower().endswith(".zip"):
                safe_leaf = f"{safe_leaf}.zip"
            cached_zip = cache_slot / safe_leaf
            if cached_zip.is_file() and not cached_zip.is_symlink() and zipfile.is_zipfile(cached_zip):
                return cached_zip

            if tx is None:
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    zf.writestr(
                        "CatalogMod/manifest.json",
                        json.dumps({"Name": safe_leaf[:-4], "Version": "1.0.0", "UniqueID": "Catalog.Demo"}),
                    )
                cached_zip.write_bytes(buf.getvalue())
                return cached_zip

            if not parsed.path.lower().endswith(".zip") and "/download/" not in parsed.path.lower():
                raise ApiError(
                    "SAFETY_VIOLATION",
                    "This mod has to be downloaded from its own page. Download the .zip there, then add it from your phone.",
                    status=400,
                )

            req = urllib.request.Request(
                raw_url,
                headers={"User-Agent": f"AllyCompanion/{__version__}"},
            )
            tmp_download = cache_slot / f".{os.getpid()}.part"
            try:
                with _open_catalog_url(req, timeout=30) as resp:
                    total = 0
                    with tmp_download.open("wb") as out_fh:
                        while True:
                            chunk = resp.read(65536)
                            if not chunk:
                                break
                            total += len(chunk)
                            if total > MAX_CATALOG_ARCHIVE_BYTES:
                                raise ApiError(
                                    "SAFETY_VIOLATION",
                                    "This mod is larger than 256 MiB. Download the .zip from its page, then add it with Ally Companion on a computer.",
                                    status=413,
                                )
                            out_fh.write(chunk)
                if not zipfile.is_zipfile(tmp_download):
                    raise ApiError(
                        "SAFETY_VIOLATION",
                        "The download was not a .zip file. Get the mod from its own page.",
                        status=400,
                    )
                os.replace(tmp_download, cached_zip)
                return cached_zip
            except ApiError:
                tmp_download.unlink(missing_ok=True)
                raise
            except OSError as exc:
                tmp_download.unlink(missing_ok=True)
                raise ApiError(
                    "SAFETY_VIOLATION",
                    f"The mod could not be downloaded. Check the internet connection and try again. ({exc})",
                    status=400,
                ) from exc

        raise ApiError(
            "SAFETY_VIOLATION",
            f"Unsupported mod install source type {src_type!r} (expected 'upload', 'inbox', or 'catalog').",
            status=400,
        )

    def _handle_sse_stream(
        self,
        *,
        query: dict[str, list[str]],
        client: AuthenticatedClient,
    ) -> None:
        job_id = (query.get("job_id", [""])[0] or "").strip() or None
        raw_max = (query.get("max_events", ["0"])[0] or "0").strip()
        try:
            max_events = max(0, int(raw_max))
        except ValueError:
            max_events = 0

        with self.state.event_stream_slot(client.client_id):
            self._stream_events(job_id=job_id, max_events=max_events, client=client)

    def _stream_events(self, *, job_id: str | None, max_events: int, client: AuthenticatedClient) -> None:
        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Connection", "close")
        self._send_security_headers()
        self.end_headers()

        revoked_flag = threading.Event()

        def _on_revoke(revoked_cid: str) -> None:
            if revoked_cid == client.client_id:
                revoked_flag.set()

        self.state.pairing_manager.add_revocation_listener(_on_revoke)
        hb_interval = max(0.2, float(self.state.heartbeat_interval_seconds))
        last_hb = time.monotonic()
        sent = 0

        try:
            with self.state.subscribe_events(job_id=job_id) as ev_q:
                while not self.state.shutdown_event.is_set() and not revoked_flag.is_set():
                    dev = self.state.pairing_manager.get_device(client.client_id)
                    if dev is None or dev.get("revoked"):
                        break

                    wait_s = max(0.05, min(1.0, hb_interval - (time.monotonic() - last_hb)))
                    try:
                        item = ev_q.get(timeout=wait_s)
                        sse_event, payload = self._normalize_sse_event(item)
                        frame = f"event: {sse_event}\ndata: {json.dumps(payload)}\n\n".encode()
                        self.wfile.write(frame)
                        self.wfile.flush()
                        sent += 1
                        job_status = str((payload.get("job") or {}).get("status") or "")
                        if (max_events and sent >= max_events) or (
                            job_id and job_status in ("completed", "failed", "cancelled")
                        ):
                            break
                    except queue.Empty:
                        now = time.monotonic()
                        if (now - last_hb) >= hb_interval:
                            last_hb = now
                            hb = self.state.build_heartbeat_payload()
                            frame = f"event: system.heartbeat\ndata: {json.dumps(hb)}\n\n".encode()
                            self.wfile.write(frame)
                            self.wfile.flush()
                            sent += 1
                            if max_events and sent >= max_events:
                                break
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        break
        finally:
            self.state.pairing_manager.remove_revocation_listener(_on_revoke)

    @staticmethod
    def _normalize_sse_event(raw: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        ev = str(raw.get("event") or "job.progress")
        job_obj = raw.get("job") if isinstance(raw.get("job"), dict) else {}
        if ev in ("queued", "running", "progress", "job.progress"):
            mapped = "job.progress"
        elif ev in ("completed", "job.completed"):
            mapped = "job.completed"
        elif ev in ("failed", "cancelled", "job.failed"):
            mapped = "job.failed"
        else:
            mapped = ev

        payload: dict[str, Any] = {**raw, "event": mapped}
        if mapped in ("job.progress", "job.completed", "job.failed"):
            payload["job_id"] = str(raw.get("job_id") or job_obj.get("job_id") or "")
        if mapped == "job.progress":
            raw_pct = raw.get("progress_pct")
            if raw_pct is None:
                raw_pct = job_obj.get("progress_pct")
            payload["progress_pct"] = max(0.0, min(100.0, float(raw_pct or 0.0)))
            payload["stage"] = str(raw.get("stage") or job_obj.get("stage") or "running")
            payload["message"] = str(raw.get("message") or job_obj.get("message") or "")
        elif mapped == "job.completed":
            payload["message"] = str(raw.get("message") or job_obj.get("message") or "Completed")
        elif mapped == "job.failed":
            payload["error"] = str(
                raw.get("error")
                or job_obj.get("error")
                or job_obj.get("message")
                or "Operation failed"
            )
        elif mapped == "lock.changed" and "active_lock" not in payload:
            if payload.get("locked"):
                payload["active_lock"] = {
                    "holder": str(payload.get("holder") or ""),
                    "job_id": str(payload.get("job_id") or ""),
                    "operation": str(payload.get("operation") or ""),
                    "started_at": str(payload.get("timestamp") or _now_local_iso()),
                }
            else:
                payload["active_lock"] = None
        return mapped, payload
