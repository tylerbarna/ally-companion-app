"""Bidirectional PC/Mac <-> on-handheld LWW state sync, offline cache, and SHA-256 save mirroring."""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ally_companion.config import (
    ALLOWED_OPTIONAL_FEATURE_IDS,
    CompanionConfig,
    config_dir,
    config_write_lock,
    load_config,
    save_config,
)
from ally_companion.discovery.paths import discover_environment
from ally_companion.features.computers import my_card
from ally_companion.features.mods.discovery import normalize_mod_adapter
from ally_companion.safety import (
    REMOTE_WIN_LONG_PATH_PREAMBLE,
    SAFETY_SPACE_BUFFER_BYTES,
    SafetyViolationError,
    SpaceCheck,
    assert_safe_archive_member,
    assert_safe_windows_target,
    epoch_to_local_iso,
    json_int,
    local_iso_now,
    parse_remote_json_result,
    sanitize_ssh_field,
    sha256_file,
    validate_single_folder_name,
    win_long_path,
    write_bytes_atomic,
    write_json_atomic,
)
from ally_companion.transport.base import (
    DEFAULT_TRANSFER_CHUNK_SIZE,
    HandheldTransport,
    notify_transfer_progress,
)

SYNC_SCHEMA_VERSION = 1
MAX_ACTIVITY_JOURNAL_ENTRIES = 50

SHARED_SETTING_KEYS = (
    "data_root",
    "xbox_remote_play_client",
    "pc_streaming_host",
    "custom_emulation_root",
    "hidden_features",
    "enabled_features",
)

VALID_SYNCABLE_FEATURE_IDS = ALLOWED_OPTIONAL_FEATURE_IDS

VALID_XBOX_REMOTE_PLAY_CLIENTS = frozenset({
    "xbox_app",
    "better_xcloud",
    "greenlight",
})

NEVER_SYNCED_CONFIG_FIELDS = frozenset({
    "mode",
    "host",
    "ssh_user",
    "ssh_key",
    "port",
    "nexus_api_key",
    "devices",
    "active_device_id",
    "mobile_enabled",
    "nxm_handler_registered",
    "game_info_enabled",
    "update_check_enabled",
    "copy_saves_here",
    "look_for_saves_at_start",
    "appearance",  # a screen on a desk and one in the hands need different looks
})


_now_local_iso = local_iso_now


def _now_epoch_ms() -> int:
    return int(time.time() * 1000)


def _slugify_device_key(raw: str, fallback: str = "default") -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", (raw or "").strip().lower()).strip("-._")
    cleaned = slug[:48] if slug else fallback
    return validate_single_folder_name(cleaned, "device sync key")


def resolve_device_sync_key(
    cfg: CompanionConfig | None = None,
    device_id: str = "",
) -> str:
    """Resolve a filesystem-safe per-handheld sync folder key."""
    if device_id.strip():
        return _slugify_device_key(device_id)
    active_cfg = cfg or load_config()
    if active_cfg.active_device_id.strip():
        return _slugify_device_key(active_cfg.active_device_id)
    if active_cfg.host.strip():
        return _slugify_device_key(active_cfg.host)
    if active_cfg.resolved_mode() == "local_handheld":
        return "local-handheld"
    return "default"


def synced_device_dir(
    *,
    device_key: str = "",
    cfg: CompanionConfig | None = None,
    config_directory: Path | None = None,
) -> Path:
    """Return ``config_dir() / "synced" / <device_key>`` for a paired handheld."""
    base = Path(config_directory) if config_directory is not None else config_dir()
    eff_key = _slugify_device_key(device_key) if device_key.strip() else resolve_device_sync_key(cfg)
    return base / "synced" / eff_key


def local_sync_state_path(
    *,
    device_key: str = "",
    cfg: CompanionConfig | None = None,
    config_directory: Path | None = None,
    local_handheld: bool | None = None,
) -> Path:
    """Return the local ``sync_state.json`` path (root config dir on handheld, per-device dir on PC/Mac)."""
    base = Path(config_directory) if config_directory is not None else config_dir()
    active_cfg = cfg or (load_config() if config_directory is None else CompanionConfig())
    is_handheld = (
        bool(local_handheld)
        if local_handheld is not None
        else (active_cfg.resolved_mode() == "local_handheld" and not device_key.strip())
    )
    if is_handheld:
        return base / "sync_state.json"
    return synced_device_dir(device_key=device_key, cfg=active_cfg, config_directory=base) / "sync_state.json"


_atomic_write_json = write_json_atomic


def _sanitize_shared_setting_value(key: str, raw_value: Any) -> str | list[str]:
    if key not in SHARED_SETTING_KEYS:
        raise SafetyViolationError(f"Setting {key!r} is not eligible for cross-device sync.")
    if key in ("hidden_features", "enabled_features"):
        if raw_value is None or raw_value == "":
            return []
        if not isinstance(raw_value, (list, tuple, set, frozenset)):
            raise SafetyViolationError(f"{key} must be a list of feature IDs.")
        normalized: set[str] = set()
        for item in raw_value:
            if not isinstance(item, str):
                raise SafetyViolationError(f"Invalid feature identifier in {key}: {item!r}")
            tok = item.strip().lower()
            if not tok:
                continue
            if tok not in VALID_SYNCABLE_FEATURE_IDS:
                raise SafetyViolationError(f"Unsupported feature identifier in {key}: {tok!r}")
            if key == "enabled_features" and tok == "phone_companion":
                continue
            normalized.add(tok)
        return sorted(normalized)
    val = str(raw_value if raw_value is not None else "").strip()
    if key in ("data_root", "custom_emulation_root"):
        if not val:
            return ""
        return assert_safe_windows_target(val)
    if key == "xbox_remote_play_client":
        if not val:
            return "xbox_app"
        if val not in VALID_XBOX_REMOTE_PLAY_CLIENTS:
            raise SafetyViolationError(f"Unsupported xbox_remote_play_client value: {val!r}")
        return val
    if key == "pc_streaming_host":
        return sanitize_ssh_field(val, "PC streaming host", allow_empty=True)
    return val


def _sanitize_custom_target_entry(raw_entry: Any, fallback_id: str = "") -> dict[str, str] | None:
    if raw_entry is None:
        return None
    if not isinstance(raw_entry, dict):
        return None
    name = str(raw_entry.get("name") or "").strip()
    install_dir = str(raw_entry.get("install_dir") or "").strip()
    if not name or not install_dir or "\x00" in name or "\x00" in install_dir:
        return None
    install_dir = assert_safe_windows_target(install_dir)
    raw_id = str(raw_entry.get("id") or fallback_id or "").strip()
    if not raw_id:
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "game"
        raw_id = f"custom:{slug[:48]}"
    raw_adapter = str(raw_entry.get("adapter") or "").strip()
    adapter = normalize_mod_adapter(raw_adapter) if raw_adapter else "generic"
    return {
        "id": raw_id,
        "name": name,
        "install_dir": install_dir,
        "adapter": adapter,
    }


def _journal_entry_id(entry: dict[str, Any]) -> str:
    explicit = str(entry.get("id") or "").strip()
    if explicit:
        return explicit[:64]
    blob = "|".join([
        str(int(entry.get("timestamp_ms") or 0)),
        str(entry.get("origin") or ""),
        str(entry.get("action") or ""),
        str(entry.get("summary") or ""),
    ])
    return "evt_" + hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _sanitize_journal_entries(
    raw_entries: Any,
    *,
    max_entries: int = MAX_ACTIVITY_JOURNAL_ENTRIES,
) -> list[dict[str, Any]]:
    if not isinstance(raw_entries, list):
        return []
    cap = max(1, int(max_entries))
    deduped: dict[str, dict[str, Any]] = {}
    for item in raw_entries:
        if not isinstance(item, dict):
            continue
        try:
            ts_ms = max(0, int(item.get("timestamp_ms") or 0))
        except (TypeError, ValueError):
            ts_ms = 0
        summary = str(item.get("summary") or "").strip()
        action = str(item.get("action") or "sync").strip() or "sync"
        origin = str(item.get("origin") or "companion").strip() or "companion"
        created_at = str(item.get("created_at") or "").strip()
        if not created_at:
            created_at = epoch_to_local_iso(ts_ms / 1000.0) if ts_ms > 0 else _now_local_iso()
        clean = {
            "id": _journal_entry_id({**item, "timestamp_ms": ts_ms}),
            "timestamp_ms": ts_ms,
            "created_at": created_at,
            "origin": origin[:48],
            "action": action[:64],
            "summary": summary[:280],
        }
        prev = deduped.get(clean["id"])
        if prev is None or int(clean["timestamp_ms"]) >= int(prev["timestamp_ms"]):
            deduped[clean["id"]] = clean

    ordered = sorted(
        deduped.values(),
        key=lambda e: (int(e["timestamp_ms"]), str(e["id"])),
        reverse=True,
    )
    return ordered[:cap]


def empty_sync_state(*, device_origin: str = "pc_companion") -> dict[str, Any]:
    """Create an empty canonical sync state structure."""
    return {
        "schema_version": SYNC_SCHEMA_VERSION,
        "device_origin": device_origin,
        "updated_at": 0,
        "last_synced_at": "",
        "excluded_games": {},
        "custom_mod_targets": {},
        "shared_settings": {
            "data_root": {"value": "", "updated_at": 0},
            "xbox_remote_play_client": {"value": "xbox_app", "updated_at": 0},
            "pc_streaming_host": {"value": "", "updated_at": 0},
            "custom_emulation_root": {"value": "", "updated_at": 0},
            "hidden_features": {"value": [], "updated_at": 0},
            "enabled_features": {"value": [], "updated_at": 0},
        },
        "activity_journal": [],
    }


def sanitize_sync_state(
    raw: Any,
    *,
    default_origin: str = "pc_companion",
    max_journal_entries: int = MAX_ACTIVITY_JOURNAL_ENTRIES,
) -> dict[str, Any]:
    """Validate and normalize a raw sync_state dictionary, stripping any disallowed or secret fields."""
    base = empty_sync_state(device_origin=default_origin)
    if not isinstance(raw, dict):
        return base

    base["device_origin"] = str(raw.get("device_origin") or default_origin).strip()[:48] or default_origin
    base["last_synced_at"] = str(raw.get("last_synced_at") or "").strip()[:64]
    try:
        base["updated_at"] = max(0, int(raw.get("updated_at") or 0))
    except (TypeError, ValueError):
        base["updated_at"] = 0

    raw_excl = raw.get("excluded_games")
    clean_excl: dict[str, dict[str, Any]] = {}
    if isinstance(raw_excl, dict):
        for g_key, rec in raw_excl.items():
            key_str = str(g_key or "").strip().lower()
            if not key_str or "\x00" in key_str or not isinstance(rec, dict):
                continue
            try:
                ts = max(0, int(rec.get("updated_at") or 0))
            except (TypeError, ValueError):
                ts = 0
            raw_label = str(rec.get("name") or g_key or "").strip()
            cand_rec: dict[str, Any] = {
                "excluded": bool(rec.get("excluded", False)),
                "updated_at": ts,
            }
            if raw_label:
                cand_rec["name"] = raw_label
            prev_rec = clean_excl.get(key_str)
            if prev_rec is None or (cand_rec["updated_at"], 1 if cand_rec["excluded"] else 0) >= (
                int(prev_rec["updated_at"]),
                1 if prev_rec["excluded"] else 0,
            ):
                clean_excl[key_str] = cand_rec
    base["excluded_games"] = clean_excl

    raw_targets = raw.get("custom_mod_targets")
    clean_targets: dict[str, dict[str, Any]] = {}
    if isinstance(raw_targets, dict):
        for t_id, rec in raw_targets.items():
            key_str = str(t_id or "").strip()
            if not key_str or "\x00" in key_str or not isinstance(rec, dict):
                continue
            try:
                ts = max(0, int(rec.get("updated_at") or 0))
            except (TypeError, ValueError):
                ts = 0
            raw_ent = rec.get("entry")
            if raw_ent is None:
                clean_targets[key_str] = {"entry": None, "updated_at": ts}
            else:
                try:
                    sanitized_ent = _sanitize_custom_target_entry(raw_ent, fallback_id=key_str)
                except SafetyViolationError:
                    continue
                if sanitized_ent is not None:
                    eff_id = sanitized_ent["id"]
                    clean_targets[eff_id] = {"entry": sanitized_ent, "updated_at": ts}
    base["custom_mod_targets"] = clean_targets

    raw_settings = raw.get("shared_settings")
    if isinstance(raw_settings, dict):
        for skey in SHARED_SETTING_KEYS:
            if skey in NEVER_SYNCED_CONFIG_FIELDS:
                continue
            rec = raw_settings.get(skey)
            if not isinstance(rec, dict):
                continue
            try:
                ts = max(0, int(rec.get("updated_at") or 0))
            except (TypeError, ValueError):
                ts = 0
            try:
                clean_val = _sanitize_shared_setting_value(skey, rec.get("value", ""))
            except SafetyViolationError:
                continue
            base["shared_settings"][skey] = {"value": clean_val, "updated_at": ts}

    base["activity_journal"] = _sanitize_journal_entries(
        raw.get("activity_journal"),
        max_entries=max_journal_entries,
    )
    return base


def seed_sync_state_from_config(
    cfg: CompanionConfig,
    existing_state: dict[str, Any] | None = None,
    *,
    seed_timestamp_ms: int = 1,
    default_origin: str = "",
) -> dict[str, Any]:
    """Ensure pre-existing non-default shared config entries are tracked in sync_state without touching secrets."""
    origin = default_origin or (
        "local_handheld" if cfg.resolved_mode() == "local_handheld" else "pc_companion"
    )
    state = sanitize_sync_state(existing_state, default_origin=origin)
    seed_ts = max(1, int(seed_timestamp_ms))

    for g_id in (cfg.excluded_games or []):
        raw_g = str(g_id or "").strip()
        clean_g = raw_g.lower()
        if clean_g and clean_g not in state["excluded_games"]:
            state["excluded_games"][clean_g] = {"excluded": True, "updated_at": seed_ts, "name": raw_g}

    for target in (cfg.custom_mod_targets or []):
        if not isinstance(target, dict):
            continue
        try:
            clean_ent = _sanitize_custom_target_entry(target)
        except SafetyViolationError:
            continue
        if clean_ent and clean_ent["id"] not in state["custom_mod_targets"]:
            state["custom_mod_targets"][clean_ent["id"]] = {
                "entry": clean_ent,
                "updated_at": seed_ts,
            }

    defaults: dict[str, Any] = {
        "data_root": "",
        "xbox_remote_play_client": "xbox_app",
        "pc_streaming_host": "",
        "custom_emulation_root": "",
        "hidden_features": [],
        "enabled_features": [],
    }
    for skey in SHARED_SETTING_KEYS:
        cur_rec = state["shared_settings"].get(skey) or {"value": defaults[skey], "updated_at": 0}
        if int(cur_rec.get("updated_at") or 0) == 0:
            raw_cfg_val = getattr(cfg, skey, defaults[skey])
            try:
                clean_val = _sanitize_shared_setting_value(skey, raw_cfg_val)
            except SafetyViolationError:
                continue
            if clean_val != defaults[skey]:
                state["shared_settings"][skey] = {"value": clean_val, "updated_at": seed_ts}

    return state


def _resolve_local_cfg_seed_ts(config_directory: Path | None) -> int:
    base_dir = Path(config_directory).expanduser() if config_directory is not None else config_dir()
    cfg_file = base_dir / "config.json"
    if cfg_file.is_file() and not cfg_file.is_symlink():
        try:
            return max(1, int(cfg_file.stat().st_mtime * 1000))
        except OSError:
            return 1
    return 1


def _pc_has_other_synced_device_states(
    eff_device_key: str,
    config_directory: Path | None,
) -> bool:
    base_dir = Path(config_directory).expanduser() if config_directory is not None else config_dir()
    synced_root = base_dir / "synced"
    if not synced_root.is_dir():
        return False
    try:
        for child in synced_root.iterdir():
            if child.is_dir() and child.name != eff_device_key and (child / "sync_state.json").is_file():
                return True
    except OSError:
        return False
    return False


def load_local_sync_state(
    *,
    device_key: str = "",
    cfg: CompanionConfig | None = None,
    config_directory: Path | None = None,
    local_handheld: bool | None = None,
    seed_timestamp_ms: int | None = None,
) -> dict[str, Any]:
    """Load and validate local ``sync_state.json``, seeding once from single-device config if absent."""
    active_cfg = cfg or (load_config() if config_directory is None else CompanionConfig())
    is_hh = (active_cfg.resolved_mode() == "local_handheld") if local_handheld is None else bool(local_handheld)
    origin = "local_handheld" if is_hh else "pc_companion"
    eff_key = _slugify_device_key(device_key) if device_key.strip() else resolve_device_sync_key(active_cfg)
    path = local_sync_state_path(
        device_key=eff_key,
        cfg=active_cfg,
        config_directory=config_directory,
        local_handheld=is_hh,
    )
    seed_ts = _resolve_local_cfg_seed_ts(config_directory) if seed_timestamp_ms is None else seed_timestamp_ms
    if not path.is_file():
        if not is_hh and _pc_has_other_synced_device_states(eff_key, config_directory):
            return empty_sync_state(device_origin=origin)
        return seed_sync_state_from_config(active_cfg, None, seed_timestamp_ms=seed_ts, default_origin=origin)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        if not is_hh and _pc_has_other_synced_device_states(eff_key, config_directory):
            return empty_sync_state(device_origin=origin)
        return seed_sync_state_from_config(active_cfg, None, seed_timestamp_ms=seed_ts, default_origin=origin)
    return sanitize_sync_state(raw, default_origin=origin)


def save_local_sync_state(
    state: dict[str, Any],
    *,
    device_key: str = "",
    cfg: CompanionConfig | None = None,
    config_directory: Path | None = None,
    local_handheld: bool | None = None,
) -> Path:
    """Sanitize and atomically persist ``sync_state.json``."""
    active_cfg = cfg or (load_config() if config_directory is None else CompanionConfig())
    is_hh = (active_cfg.resolved_mode() == "local_handheld") if local_handheld is None else bool(local_handheld)
    origin = "local_handheld" if is_hh else "pc_companion"
    clean_state = sanitize_sync_state(state, default_origin=origin)
    path = local_sync_state_path(
        device_key=device_key,
        cfg=active_cfg,
        config_directory=config_directory,
        local_handheld=is_hh,
    )
    return _atomic_write_json(path, clean_state)


def _next_monotonic_ts(state: dict[str, Any], requested_ms: int | None = None) -> int:
    if requested_ms is not None:
        return max(1, int(requested_ms))
    highest = int(state.get("updated_at") or 0)
    for rec in (state.get("excluded_games") or {}).values():
        if isinstance(rec, dict):
            highest = max(highest, int(rec.get("updated_at") or 0))
    for rec in (state.get("custom_mod_targets") or {}).values():
        if isinstance(rec, dict):
            highest = max(highest, int(rec.get("updated_at") or 0))
    for rec in (state.get("shared_settings") or {}).values():
        if isinstance(rec, dict):
            highest = max(highest, int(rec.get("updated_at") or 0))
    return max(_now_epoch_ms(), highest + 1)


def apply_sync_state_to_config(
    cfg: CompanionConfig,
    sync_state: dict[str, Any],
) -> CompanionConfig:
    """Project merged shared preferences onto ``cfg`` while keeping mode, SSH keys, and API keys untouched."""
    clean = sanitize_sync_state(sync_state)

    # Preserve device-private connection and credential fields unconditionally
    preserved = {field: getattr(cfg, field) for field in NEVER_SYNCED_CONFIG_FIELDS if hasattr(cfg, field)}

    active_excluded = sorted(
        str(rec.get("name") or g_key)
        for g_key, rec in clean["excluded_games"].items()
        if isinstance(rec, dict) and bool(rec.get("excluded"))
    )
    cfg.excluded_games = active_excluded

    active_targets: list[dict[str, Any]] = []
    for t_id in sorted(clean["custom_mod_targets"]):
        rec = clean["custom_mod_targets"][t_id]
        ent = rec.get("entry") if isinstance(rec, dict) else None
        if isinstance(ent, dict):
            active_targets.append(dict(ent))
    cfg.custom_mod_targets = active_targets

    for skey in SHARED_SETTING_KEYS:
        rec = clean["shared_settings"].get(skey)
        if isinstance(rec, dict) and int(rec.get("updated_at") or 0) > 0:
            clean_val = _sanitize_shared_setting_value(skey, rec.get("value"))
            setattr(cfg, skey, list(clean_val) if isinstance(clean_val, list) else str(clean_val))

    for field, original_value in preserved.items():
        setattr(cfg, field, original_value)

    dr_rec = clean["shared_settings"].get("data_root")
    if (
        isinstance(dr_rec, dict)
        and int(dr_rec.get("updated_at") or 0) > 0
        and isinstance(cfg.devices, list)
        and cfg.devices
    ):
        updated_devices = [dict(d) if isinstance(d, dict) else d for d in cfg.devices]
        act_id = str(cfg.active_device_id or "").strip()
        target_dev = next(
            (
                d
                for d in updated_devices
                if isinstance(d, dict) and act_id and str(d.get("id") or "") == act_id
            ),
            None,
        )
        if target_dev is None:
            target_dev = next((d for d in updated_devices if isinstance(d, dict)), None)
        if target_dev is not None:
            target_dev["data_root"] = cfg.data_root
            cfg.devices = updated_devices

    return cfg


def capture_shared_settings(cfg: CompanionConfig) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Copy the shared settings and mod folders a feature setup can change, to compare them afterwards."""
    settings = {
        "hidden_features": list(cfg.hidden_features or []),
        "enabled_features": list(cfg.enabled_features or []),
        "custom_emulation_root": str(cfg.custom_emulation_root or ""),
        "pc_streaming_host": str(cfg.pc_streaming_host or ""),
    }
    targets = {str(t.get("id") or ""): dict(t) for t in (cfg.custom_mod_targets or []) if isinstance(t, dict)}
    return settings, targets


def diff_shared_settings(
    cfg: CompanionConfig, before: tuple[dict[str, Any], dict[str, dict[str, Any]]]
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return the shared settings that changed since `before`, and the mod folders that are new or changed."""
    old_settings, old_targets = before
    settings, _ = capture_shared_settings(cfg)
    changed = {key: value for key, value in settings.items() if value != old_settings[key]}
    upserted = [
        dict(t)
        for t in (cfg.custom_mod_targets or [])
        if isinstance(t, dict) and old_targets.get(str(t.get("id") or "")) != t
    ]
    return changed, upserted


def record_local_mutation(
    cfg: CompanionConfig,
    *,
    excluded_game_changes: dict[str, bool] | None = None,
    custom_target_upserts: list[dict[str, Any]] | None = None,
    custom_target_removals: list[str] | None = None,
    shared_settings_changes: dict[str, Any] | None = None,
    activity_action: str = "",
    activity_summary: str = "",
    device_key: str = "",
    config_directory: Path | None = None,
    local_handheld: bool | None = None,
    now_ms: int | None = None,
    persist_config: bool = True,
    max_journal_entries: int = MAX_ACTIVITY_JOURNAL_ENTRIES,
) -> dict[str, Any]:
    """Record a local user preference mutation with LWW timestamps and tombstones (zero background polling)."""
    # Read, change, and write as one step so two companion processes cannot drop each other's change.
    with config_write_lock(config_directory):
        return _record_local_mutation_locked(
            cfg,
            excluded_game_changes=excluded_game_changes,
            custom_target_upserts=custom_target_upserts,
            custom_target_removals=custom_target_removals,
            shared_settings_changes=shared_settings_changes,
            activity_action=activity_action,
            activity_summary=activity_summary,
            device_key=device_key,
            config_directory=config_directory,
            local_handheld=local_handheld,
            now_ms=now_ms,
            persist_config=persist_config,
            max_journal_entries=max_journal_entries,
        )


def _record_local_mutation_locked(
    cfg: CompanionConfig,
    *,
    excluded_game_changes: dict[str, bool] | None,
    custom_target_upserts: list[dict[str, Any]] | None,
    custom_target_removals: list[str] | None,
    shared_settings_changes: dict[str, Any] | None,
    activity_action: str,
    activity_summary: str,
    device_key: str,
    config_directory: Path | None,
    local_handheld: bool | None,
    now_ms: int | None,
    persist_config: bool,
    max_journal_entries: int,
) -> dict[str, Any]:
    origin = "local_handheld" if cfg.resolved_mode() == "local_handheld" else "pc_companion"
    state = load_local_sync_state(
        device_key=device_key,
        cfg=cfg,
        config_directory=config_directory,
        local_handheld=local_handheld,
    )
    ts = _next_monotonic_ts(state, requested_ms=now_ms)
    auto_summaries: list[str] = []

    for raw_game, is_excluded in (excluded_game_changes or {}).items():
        raw_label = str(raw_game or "").strip()
        g_key = raw_label.lower()
        if not g_key:
            continue
        state["excluded_games"][g_key] = {
            "excluded": bool(is_excluded),
            "updated_at": ts,
            "name": raw_label,
        }
        verb = "Excluded" if is_excluded else "Restored"
        auto_summaries.append(f"{verb} game '{raw_label}' in mod manager")

    for raw_target in (custom_target_upserts or []):
        clean_ent = _sanitize_custom_target_entry(raw_target)
        if clean_ent is None:
            raise SafetyViolationError("Custom mod target requires valid name and install_dir.")
        state["custom_mod_targets"][clean_ent["id"]] = {
            "entry": clean_ent,
            "updated_at": ts,
        }
        auto_summaries.append(f"Saved custom mod target '{clean_ent['name']}'")

    for raw_remove in (custom_target_removals or []):
        needle = str(raw_remove or "").strip()
        if not needle:
            continue
        matched_ids = [
            tid
            for tid, rec in state["custom_mod_targets"].items()
            if tid.lower() == needle.lower()
            or (
                isinstance(rec.get("entry"), dict)
                and str(rec["entry"].get("name") or "").lower() == needle.lower()
            )
        ]
        if not matched_ids:
            tomb_id = needle if needle.startswith("custom:") else f"custom:{_slugify_device_key(needle, 'game')}"
            matched_ids = [tomb_id]
        for tid in matched_ids:
            state["custom_mod_targets"][tid] = {
                "entry": None,
                "updated_at": ts,
            }
        auto_summaries.append(f"Removed custom mod target '{needle}'")

    for raw_key, raw_val in (shared_settings_changes or {}).items():
        if raw_key in NEVER_SYNCED_CONFIG_FIELDS:
            raise SafetyViolationError(
                f"Field {raw_key!r} is device-private and can never be synced across devices."
            )
        clean_val = _sanitize_shared_setting_value(raw_key, raw_val)
        state["shared_settings"][raw_key] = {
            "value": clean_val,
            "updated_at": ts,
        }
        auto_summaries.append(f"Updated shared setting '{raw_key}'")

    eff_summary = activity_summary.strip() or "; ".join(auto_summaries)
    if eff_summary or activity_action.strip():
        created_iso = epoch_to_local_iso(ts / 1000.0)
        journal_item = {
            "id": f"evt_{ts}_{origin}_{secrets.token_hex(4)}",
            "timestamp_ms": ts,
            "created_at": created_iso,
            "origin": origin,
            "action": (activity_action.strip() or "update_preferences")[:64],
            "summary": (eff_summary or activity_action.strip())[:280],
        }
        state["activity_journal"] = _sanitize_journal_entries(
            [journal_item, *state.get("activity_journal", [])],
            max_entries=max_journal_entries,
        )

    state["updated_at"] = max(int(state.get("updated_at") or 0), ts)
    apply_sync_state_to_config(cfg, state)
    save_local_sync_state(
        state,
        device_key=device_key,
        cfg=cfg,
        config_directory=config_directory,
        local_handheld=local_handheld,
    )
    if persist_config:
        save_config(cfg, None if config_directory is None else Path(config_directory) / "config.json")
    return state


def merge_sync_states(
    local_state: dict[str, Any],
    remote_state: dict[str, Any],
    *,
    max_journal_entries: int = MAX_ACTIVITY_JOURNAL_ENTRIES,
) -> dict[str, Any]:
    """Deterministically merge two sync_state documents via per-item/per-field LWW and tombstones."""
    loc = sanitize_sync_state(local_state, default_origin="pc_companion", max_journal_entries=max_journal_entries)
    rem = sanitize_sync_state(remote_state, default_origin="local_handheld", max_journal_entries=max_journal_entries)

    merged = empty_sync_state(device_origin=loc["device_origin"])
    merged["updated_at"] = max(int(loc.get("updated_at") or 0), int(rem.get("updated_at") or 0))
    merged["last_synced_at"] = _now_local_iso()

    # 1. Per-game excluded_games LWW + tombstone merge
    all_games = sorted(set(loc["excluded_games"]) | set(rem["excluded_games"]))
    for g_key in all_games:
        a = loc["excluded_games"].get(g_key)
        b = rem["excluded_games"].get(g_key)
        if a is None:
            merged["excluded_games"][g_key] = dict(b)  # type: ignore[arg-type]
        elif b is None:
            merged["excluded_games"][g_key] = dict(a)
        else:
            key_a = (int(a["updated_at"]), 1 if a["excluded"] else 0)
            key_b = (int(b["updated_at"]), 1 if b["excluded"] else 0)
            merged["excluded_games"][g_key] = dict(a if key_a >= key_b else b)

    # 2. Per-ID custom_mod_targets LWW + tombstone (entry=None) merge
    all_targets = sorted(set(loc["custom_mod_targets"]) | set(rem["custom_mod_targets"]))
    for t_id in all_targets:
        a = loc["custom_mod_targets"].get(t_id)
        b = rem["custom_mod_targets"].get(t_id)
        if a is None:
            merged["custom_mod_targets"][t_id] = dict(b)  # type: ignore[arg-type]
        elif b is None:
            merged["custom_mod_targets"][t_id] = dict(a)
        else:
            ser_a = json.dumps(a.get("entry"), sort_keys=True)
            ser_b = json.dumps(b.get("entry"), sort_keys=True)
            key_a = (int(a["updated_at"]), 0 if a.get("entry") is None else 1, ser_a)
            key_b = (int(b["updated_at"]), 0 if b.get("entry") is None else 1, ser_b)
            winner = a if key_a >= key_b else b
            merged["custom_mod_targets"][t_id] = {
                "entry": dict(winner["entry"]) if isinstance(winner.get("entry"), dict) else None,
                "updated_at": int(winner["updated_at"]),
            }

    # 3. Per-field shared_settings LWW merge (strictly limited to SHARED_SETTING_KEYS)
    for skey in SHARED_SETTING_KEYS:
        default_v: Any = [] if skey in ("hidden_features", "enabled_features") else ""
        a = loc["shared_settings"].get(skey) or {"value": default_v, "updated_at": 0}
        b = rem["shared_settings"].get(skey) or {"value": default_v, "updated_at": 0}
        key_a = (int(a["updated_at"]), json.dumps(a.get("value"), sort_keys=True))
        key_b = (int(b["updated_at"]), json.dumps(b.get("value"), sort_keys=True))
        winner = a if key_a >= key_b else b
        merged["shared_settings"][skey] = {
            "value": _sanitize_shared_setting_value(skey, winner.get("value", default_v)),
            "updated_at": int(winner["updated_at"]),
        }

    # 4. Deduplicated 50-entry cross-device activity_journal
    merged["activity_journal"] = _sanitize_journal_entries(
        [*loc.get("activity_journal", []), *rem.get("activity_journal", [])],
        max_entries=max_journal_entries,
    )
    return merged


def _validate_remote_dir_override(raw_dir: str) -> str:
    cleaned = (raw_dir or "").strip()
    if not cleaned:
        return ""
    return assert_safe_windows_target(cleaned)


def _assert_not_local_handheld_self_sync(
    cfg: CompanionConfig,
    transport: HandheldTransport,
    remote_override: str = "",
) -> None:
    if (
        not (remote_override or "").strip()
        and cfg.resolved_mode() == "local_handheld"
        and getattr(transport, "mode_name", "") == "local_handheld"
    ):
        raise SafetyViolationError("Sync runs on a PC or Mac that is paired with the handheld, not on the handheld itself.")


def sync_bidirectional_state(
    transport: HandheldTransport,
    *,
    cfg: CompanionConfig | None = None,
    device_key: str = "",
    config_directory: Path | None = None,
    remote_config_dir_override: str = "",
    persist_local: bool = True,
    max_journal_entries: int = MAX_ACTIVITY_JOURNAL_ENTRIES,
    timeout: int = 25,
) -> dict[str, Any]:
    """Merge PC/Mac and on-handheld sync_state.json bidirectionally without copying mode, SSH keys, or API keys."""
    active_cfg = cfg or (load_config() if config_directory is None else CompanionConfig())
    _assert_not_local_handheld_self_sync(active_cfg, transport, remote_config_dir_override)
    eff_key = _slugify_device_key(device_key) if device_key.strip() else resolve_device_sync_key(active_cfg)
    safe_remote_override = _validate_remote_dir_override(remote_config_dir_override)

    seed_ts: int | None = None
    first_time_here = not local_sync_state_path(
        device_key=eff_key, cfg=active_cfg, config_directory=config_directory, local_handheld=False
    ).is_file()
    local_seeded = load_local_sync_state(
        device_key=eff_key,
        cfg=active_cfg,
        config_directory=config_directory,
    )

    read_remote_py = """
import json, os

override_dir = %s
if override_dir:
    if os.name == "nt" and str(override_dir).strip().startswith("/"):
        raise ValueError(f"Drive-less forward-slash config override blocked on Windows: {override_dir}")
    cfg_dir = override_dir
else:
    env_dir = os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip()
    if env_dir:
        cfg_dir = os.path.expanduser(env_dir)
    else:
        up = os.environ.get("USERPROFILE") or os.path.expanduser("~")
        cfg_dir = os.path.join(up, ".ally-companion")

cfg_path = os.path.join(cfg_dir, "config.json")
sync_path = os.path.join(cfg_dir, "sync_state.json")

remote_cfg = {}
cfg_mtime_ms = 1
if os.path.isfile(cfg_path) and not os.path.islink(cfg_path):
    try:
        cfg_mtime_ms = max(1, int(os.path.getmtime(cfg_path) * 1000))
        with open(cfg_path, "r", encoding="utf-8-sig") as cfh:
            parsed = json.loads(cfh.read())
            if isinstance(parsed, dict):
                remote_cfg = parsed
    except (OSError, ValueError):
        remote_cfg = {}

remote_sync = None
if os.path.isfile(sync_path) and not os.path.islink(sync_path):
    try:
        with open(sync_path, "r", encoding="utf-8") as sfh:
            parsed_s = json.loads(sfh.read())
            if isinstance(parsed_s, dict):
                remote_sync = parsed_s
    except (OSError, ValueError):
        remote_sync = None

# Strip secrets before returning remote_cfg summary over stdout
public_remote_cfg = {
    "mode": remote_cfg.get("mode", "local_handheld"),
    "data_root": remote_cfg.get("data_root", ""),
    "excluded_games": remote_cfg.get("excluded_games") or [],
    "xbox_remote_play_client": remote_cfg.get("xbox_remote_play_client", "xbox_app"),
    "pc_streaming_host": remote_cfg.get("pc_streaming_host", ""),
    "custom_emulation_root": remote_cfg.get("custom_emulation_root", ""),
    "hidden_features": remote_cfg.get("hidden_features") or [],
    "enabled_features": remote_cfg.get("enabled_features") or [],
    "custom_mod_targets": remote_cfg.get("custom_mod_targets") or [],
}

print(json.dumps({
    "ok": True,
    "remote_config_dir": cfg_dir,
    "cfg_mtime_ms": cfg_mtime_ms,
    "remote_cfg": public_remote_cfg,
    "remote_sync": remote_sync,
}))
""" % json.dumps(safe_remote_override)  # noqa: UP031

    read_res = transport.run_python(read_remote_py, timeout=timeout)
    if not read_res.ok or not read_res.stdout.strip():
        raise SafetyViolationError(
            (read_res.stderr or "Could not read remote handheld sync state.").strip()
        )
    remote_payload = json.loads(read_res.stdout)
    remote_cfg_dir = str(remote_payload.get("remote_config_dir") or "")
    remote_cfg_summary = remote_payload.get("remote_cfg") if isinstance(remote_payload.get("remote_cfg"), dict) else {}
    remote_temp_cfg = CompanionConfig(
        mode="local_handheld",
        data_root=str(remote_cfg_summary.get("data_root") or ""),
        excluded_games=list(remote_cfg_summary.get("excluded_games") or []),
        xbox_remote_play_client=str(remote_cfg_summary.get("xbox_remote_play_client") or "xbox_app"),
        pc_streaming_host=str(remote_cfg_summary.get("pc_streaming_host") or ""),
        custom_emulation_root=str(remote_cfg_summary.get("custom_emulation_root") or ""),
        hidden_features=list(remote_cfg_summary.get("hidden_features") or []),
        enabled_features=list(remote_cfg_summary.get("enabled_features") or []),
        custom_mod_targets=list(remote_cfg_summary.get("custom_mod_targets") or []),
    )
    raw_remote_sync = remote_payload.get("remote_sync")
    if isinstance(raw_remote_sync, dict):
        remote_seeded = sanitize_sync_state(raw_remote_sync, default_origin="local_handheld")
        if first_time_here:
            # Another computer has set this handheld up. Its choices count, also when this computer's settings file is newer.
            seed_ts = 1
            local_seeded = load_local_sync_state(
                device_key=eff_key, cfg=active_cfg, config_directory=config_directory, seed_timestamp_ms=seed_ts
            )
    else:
        remote_seeded = seed_sync_state_from_config(
            remote_temp_cfg,
            None,
            seed_timestamp_ms=max(1, json_int(remote_payload.get("cfg_mtime_ms", 1), "cfg_mtime_ms")),
            default_origin="local_handheld",
        )

    merged = merge_sync_states(
        local_seeded,
        remote_seeded,
        max_journal_entries=max_journal_entries,
    )

    merged_for_remote = dict(merged)
    merged_for_remote["device_origin"] = "local_handheld"

    projected_remote = CompanionConfig(mode="local_handheld")
    apply_sync_state_to_config(projected_remote, merged_for_remote)
    remote_shared_patch = {
        "excluded_games": projected_remote.excluded_games or [],
        "custom_mod_targets": projected_remote.custom_mod_targets or [],
        "data_root": projected_remote.data_root,
        "xbox_remote_play_client": projected_remote.xbox_remote_play_client,
        "pc_streaming_host": projected_remote.pc_streaming_host,
        "custom_emulation_root": projected_remote.custom_emulation_root,
        "hidden_features": list(projected_remote.hidden_features or []),
        "enabled_features": list(projected_remote.enabled_features or []),
    }

    write_remote_py = """
import json, os, secrets, time

seen_sync = json.loads(%s)
cfg_dir = json.loads(%s)
if os.name == "nt" and str(cfg_dir).strip().startswith("/"):
    raise ValueError(f"Drive-less forward-slash config dir blocked on Windows: {cfg_dir}")
merged_sync = json.loads(%s)
shared_patch = json.loads(%s)
me = json.loads(%s)

os.makedirs(cfg_dir, exist_ok=True)
cfg_path = os.path.join(cfg_dir, "config.json")
sync_path = os.path.join(cfg_dir, "sync_state.json")

def refuse(msg):
    print(json.dumps({"ok": False, "error": msg}))
    raise SystemExit(0)

current_sync = None
if os.path.isfile(sync_path) and not os.path.islink(sync_path):
    try:
        with open(sync_path, "r", encoding="utf-8") as sfh:
            parsed_s = json.loads(sfh.read())
            current_sync = parsed_s if isinstance(parsed_s, dict) else None
    except (OSError, ValueError):
        current_sync = None
if current_sync != seen_sync:
    refuse("Preferences changed on the handheld during sync. Nothing was written; sync again.")

existing_cfg = {}
quarantined_config = ""
if os.path.isfile(cfg_path) and not os.path.islink(cfg_path):
    loaded = None
    try:
        with open(cfg_path, "rb") as cfh:
            cfg_bytes = cfh.read()
    except OSError as exc:
        refuse(f"Handheld settings could not be read, so they were left untouched: {exc}")
    try:
        loaded = json.loads(cfg_bytes.decode("utf-8-sig"))
    except ValueError:
        loaded = None
    if isinstance(loaded, dict):
        existing_cfg = loaded
    else:
        quarantined_config = cfg_path + ".corrupt-" + time.strftime("%%Y%%m%%d_%%H%%M%%S") + "-" + secrets.token_hex(2)
        try:
            os.replace(cfg_path, quarantined_config)
        except OSError as exc:
            refuse(f"Handheld settings are damaged and could not be moved aside: {exc}")

# Keep handheld mode pinned to local_handheld and preserve handheld-local secrets untouched
existing_cfg.setdefault("mode", "local_handheld")
if existing_cfg.get("mode") not in ("local_handheld",):
    existing_cfg["mode"] = "local_handheld"
existing_cfg.setdefault("host", "")
existing_cfg.setdefault("ssh_user", "")
existing_cfg.setdefault("ssh_key", "")
existing_cfg.setdefault("port", 22)
existing_cfg.setdefault("nexus_api_key", "")
existing_cfg.setdefault("devices", None)
existing_cfg.setdefault("active_device_id", "")

for k in (
    "excluded_games",
    "custom_mod_targets",
    "data_root",
    "xbox_remote_play_client",
    "pc_streaming_host",
    "custom_emulation_root",
    "hidden_features",
    "enabled_features",
):
    existing_cfg[k] = shared_patch[k]

raw_devs = existing_cfg.get("devices")
if isinstance(raw_devs, list) and raw_devs:
    act_id = str(existing_cfg.get("active_device_id") or "").strip()
    target_dev = next(
        (d for d in raw_devs if isinstance(d, dict) and act_id and str(d.get("id") or "") == act_id),
        None,
    )
    if target_dev is None:
        target_dev = next(
            (d for d in raw_devs if isinstance(d, dict) and str(d.get("mode") or "") == "local_handheld"),
            None,
        )
    if target_dev is None:
        target_dev = next((d for d in raw_devs if isinstance(d, dict)), None)
    if target_dev is not None:
        target_dev["data_root"] = shared_patch["data_root"]

def atomic_dump(dest_p, obj):
    tmp_p = f"{dest_p}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    try:
        with open(tmp_p, "w", encoding="utf-8", newline="\\n") as fh:
            fh.write(json.dumps(obj, indent=2) + "\\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_p, dest_p)
        try:
            os.chmod(dest_p, 0o600)
        except OSError:
            pass
    finally:
        if os.path.exists(tmp_p):
            try:
                os.remove(tmp_p)
            except OSError:
                pass

atomic_dump(sync_path, merged_sync)
atomic_dump(cfg_path, existing_cfg)
if me:
    # For the list of computers that manage this handheld. It is not worth failing a sync for.
    try:
        names_path = os.path.join(cfg_dir, "computers.json")
        names = {}
        if os.path.isfile(names_path):
            with open(names_path, "r", encoding="utf-8-sig") as nfh:
                names = json.load(nfh)
        names = names if isinstance(names, dict) else {}
        names[me["fingerprint"]] = {"name": me["name"], "last_seen": time.time()}
        atomic_dump(names_path, names)
    except (OSError, ValueError):
        pass
print(json.dumps({"ok": True, "remote_mode": existing_cfg["mode"], "remote_config_path": cfg_path,
                  "quarantined_config": quarantined_config}))
""" % (  # noqa: UP031
        repr(json.dumps(raw_remote_sync if isinstance(raw_remote_sync, dict) else None)),
        repr(json.dumps(remote_cfg_dir)),
        repr(json.dumps(merged_for_remote)),
        repr(json.dumps(remote_shared_patch)),
        repr(json.dumps(my_card(active_cfg.ssh_key))),
    )

    write_res = transport.run_python(write_remote_py, timeout=timeout)
    if not write_res.ok or not write_res.stdout.strip():
        raise SafetyViolationError(
            (write_res.stderr or "Failed writing merged sync state to handheld.").strip()
        )
    write_info = json.loads(write_res.stdout)
    if not write_info.get("ok"):
        raise SafetyViolationError(str(write_info.get("error") or "Handheld rejected merged sync state update."))

    if persist_local:
        with config_write_lock(config_directory):
            latest_local = load_local_sync_state(
                device_key=eff_key,
                cfg=active_cfg,
                config_directory=config_directory,
                seed_timestamp_ms=seed_ts,
            )
            if latest_local != local_seeded:
                # A preference changed on this computer while the handheld was being contacted.
                merged = merge_sync_states(merged, latest_local, max_journal_entries=max_journal_entries)
            apply_sync_state_to_config(active_cfg, merged)
            save_local_sync_state(
                merged,
                device_key=eff_key,
                cfg=active_cfg,
                config_directory=config_directory,
            )
            save_config(
                active_cfg,
                None if config_directory is None else Path(config_directory) / "config.json",
            )
    else:
        apply_sync_state_to_config(active_cfg, merged)

    return {
        "ok": True,
        "device_key": eff_key,
        "synced_at": merged["last_synced_at"],
        "local_mode": active_cfg.mode,
        "remote_mode": str(write_info.get("remote_mode") or "local_handheld"),
        "remote_config_dir": remote_cfg_dir,
        "remote_config_quarantined": str(write_info.get("quarantined_config") or ""),
        "excluded_games": list(active_cfg.excluded_games or []),
        "custom_mod_targets": list(active_cfg.custom_mod_targets or []),
        "shared_settings": {
            "data_root": active_cfg.data_root,
            "xbox_remote_play_client": active_cfg.xbox_remote_play_client,
            "pc_streaming_host": active_cfg.pc_streaming_host,
            "custom_emulation_root": active_cfg.custom_emulation_root,
            "hidden_features": list(active_cfg.hidden_features or []),
            "enabled_features": list(active_cfg.enabled_features or []),
        },
        "activity_journal": list(merged["activity_journal"]),
        "sync_state": merged,
    }


def _strip_sensitive_snapshot_keys(obj: Any) -> Any:
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            if str(k) in ("ssh_key", "nexus_api_key", "private_key", "password", "pin"):
                continue
            cleaned[str(k)] = _strip_sensitive_snapshot_keys(v)
        return cleaned
    if isinstance(obj, list):
        return [_strip_sensitive_snapshot_keys(item) for item in obj]
    return obj


def save_cached_handheld_snapshot(
    snapshot: dict[str, Any],
    *,
    device_key: str = "",
    cfg: CompanionConfig | None = None,
    config_directory: Path | None = None,
    extra_sections: dict[str, Any] | None = None,
) -> Path:
    """Persist an offline handheld snapshot cache so PC/Mac renders games, mods, and backups while asleep."""
    if not isinstance(snapshot, dict):
        raise SafetyViolationError("Cached handheld snapshot must be a dictionary.")
    active_cfg = cfg or (load_config() if config_directory is None else CompanionConfig())
    eff_key = _slugify_device_key(device_key) if device_key.strip() else resolve_device_sync_key(active_cfg)
    cache_dir = synced_device_dir(device_key=eff_key, cfg=active_cfg, config_directory=config_directory)
    cache_path = cache_dir / "cached_snapshot.json"

    sanitized_snap = _strip_sensitive_snapshot_keys(dict(snapshot))
    if isinstance(extra_sections, dict):
        for k, v in extra_sections.items():
            sanitized_snap[str(k)] = _strip_sensitive_snapshot_keys(v)

    sanitized_snap["device_key"] = eff_key
    sanitized_snap["cached_at"] = _now_local_iso()
    sanitized_snap["is_offline_cache"] = False
    return _atomic_write_json(cache_path, sanitized_snap)


def load_cached_handheld_snapshot(
    *,
    device_key: str = "",
    cfg: CompanionConfig | None = None,
    config_directory: Path | None = None,
    overlay_local_sync: bool = True,
) -> dict[str, Any] | None:
    """Load the persisted offline handheld snapshot cache, overlaying local sync state when present."""
    active_cfg = cfg or (load_config() if config_directory is None else CompanionConfig())
    eff_key = _slugify_device_key(device_key) if device_key.strip() else resolve_device_sync_key(active_cfg)
    cache_dir = synced_device_dir(device_key=eff_key, cfg=active_cfg, config_directory=config_directory)
    cache_path = cache_dir / "cached_snapshot.json"
    if not cache_path.is_file() or cache_path.is_symlink():
        return None
    try:
        loaded = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(loaded, dict):
        return None
    system = loaded.get("system")
    if isinstance(system, dict) and system.get("raw_error"):
        return None  # Older versions could save a failed read, which holds no games or drives.

    loaded["is_offline_cache"] = True
    loaded["device_key"] = eff_key

    if overlay_local_sync:
        state = load_local_sync_state(
            device_key=eff_key,
            cfg=active_cfg,
            config_directory=config_directory,
            local_handheld=False,
        )
        best_excl: dict[str, tuple[int, bool]] = {}
        for k, rec in (state.get("excluded_games") or {}).items():
            if not isinstance(rec, dict):
                continue
            kl = str(k or "").strip().lower()
            if not kl:
                continue
            ts = int(rec.get("updated_at") or 0)
            flag = bool(rec.get("excluded"))
            prev = best_excl.get(kl)
            if prev is None or ts >= prev[0]:
                best_excl[kl] = (ts, flag)
        if best_excl and (isinstance(loaded.get("games"), list) or isinstance(loaded.get("excluded"), list)):
            def _winning_excl_flag(gid_low: str, gname_low: str) -> bool | None:
                cands: list[tuple[int, int, bool]] = []
                for key_cand in (gid_low, gname_low):
                    if key_cand and key_cand in best_excl:
                        ts_val, flag_val = best_excl[key_cand]
                        cands.append((ts_val, 1 if flag_val else 0, flag_val))
                if not cands:
                    return None
                return max(cands, key=lambda item: (item[0], item[1]))[2]

            active_games: list[dict[str, Any]] = []
            excl_games: list[dict[str, Any]] = [
                dict(g) for g in (loaded.get("excluded") or []) if isinstance(g, dict)
            ]
            seen_excl_ids = {str(g.get("id") or "").strip().lower() for g in excl_games if str(g.get("id") or "").strip()}
            for game in (loaded.get("games") or []):
                if not isinstance(game, dict):
                    continue
                gid = str(game.get("id") or "").strip()
                gname = str(game.get("name") or "").strip()
                gid_l = gid.lower()
                gname_l = gname.lower()
                if _winning_excl_flag(gid_l, gname_l) is True:
                    if not gid_l or gid_l not in seen_excl_ids:
                        tagged = dict(game)
                        tagged["user_excluded"] = True
                        tagged["anti_cheat_protected"] = bool(tagged.get("anti_cheat_protected", False))
                        tagged["exclude_reason"] = "Hidden by your preferences"
                        excl_games.append(tagged)
                        if gid_l:
                            seen_excl_ids.add(gid_l)
                else:
                    active_games.append(dict(game))

            kept_excl: list[dict[str, Any]] = []
            seen_active_ids = {str(g.get("id") or "").strip().lower() for g in active_games if str(g.get("id") or "").strip()}
            for game in excl_games:
                gid = str(game.get("id") or "").strip()
                gname = str(game.get("name") or "").strip()
                gid_l = gid.lower()
                gname_l = gname.lower()
                is_user_unexcluded = _winning_excl_flag(gid_l, gname_l) is False
                reason_raw = str(game.get("exclude_reason") or "").strip()
                is_anti_cheat = bool(game.get("anti_cheat_protected")) or ("anti-cheat" in reason_raw.lower())
                is_user_hidden_entry = bool(game.get("user_excluded")) or reason_raw in (
                    "user_excluded",
                    "Hidden by your preferences",
                    "",
                )
                if is_user_unexcluded and not is_anti_cheat and is_user_hidden_entry:
                    if not gid_l or gid_l not in seen_active_ids:
                        restored = dict(game)
                        restored["user_excluded"] = False
                        restored.pop("exclude_reason", None)
                        active_games.append(restored)
                        if gid_l:
                            seen_active_ids.add(gid_l)
                else:
                    kept_excl.append(game)
            loaded["games"] = active_games
            loaded["excluded"] = kept_excl

        active_targets = [
            dict(rec["entry"])
            for _, rec in sorted((state.get("custom_mod_targets") or {}).items())
            if isinstance(rec, dict) and isinstance(rec.get("entry"), dict)
        ]
        loaded["synced_custom_mod_targets"] = active_targets
        loaded["activity_journal"] = list(state.get("activity_journal") or [])

    return loaded


def _join_remote_path(base_dir: str, *segments: str) -> str:
    if base_dir.startswith("/") and not base_dir.startswith("//"):
        clean = base_dir.rstrip("/") or "/"
        return clean + "/" + "/".join(segments) if segments else clean
    clean = base_dir.rstrip("\\/")
    return clean + "\\" + "\\".join(segments) if segments else clean


class _LocalHashCache:
    """Remember SHA-256 digests by size and modification time so unchanged snapshots are not re-read every sync.

    Transfers are still verified in full; the cache only decides what looks already mirrored.
    """

    def __init__(self, path: Path | None) -> None:
        self._path = path
        self._old: dict[str, Any] = {}
        self._new: dict[str, list[Any]] = {}
        if path is not None:
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                loaded = {}
            self._old = loaded if isinstance(loaded, dict) else {}

    def digest(self, fp: Path) -> str:
        st = fp.stat()
        known = self._old.get(str(fp))
        if isinstance(known, list) and known[:2] == [st.st_size, st.st_mtime_ns] and len(known) == 3:
            sha = str(known[2])
        else:
            sha = sha256_file(fp).lower()
        self._new[str(fp)] = [st.st_size, st.st_mtime_ns, sha]
        return sha

    def save(self) -> None:
        if self._path is not None and self._new != self._old:
            with contextlib.suppress(OSError):
                _atomic_write_json(self._path, self._new)


def _scan_local_save_items(
    local_saves_dir: Path,
    hash_cache_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    cache = _LocalHashCache(hash_cache_path)
    items = _scan_local_save_items_cached(local_saves_dir, cache)
    cache.save()
    return items


def _scan_local_save_items_cached(
    local_saves_dir: Path,
    cache: _LocalHashCache,
) -> dict[str, dict[str, Any]]:
    items: dict[str, dict[str, Any]] = {}
    if not local_saves_dir.is_dir() or local_saves_dir.is_symlink():
        return items

    for entry in sorted(local_saves_dir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or entry.name.startswith(".ally-deleting-"):
            continue
        try:
            safe_name = validate_single_folder_name(entry.name, "save backup name")
        except SafetyViolationError:
            continue

        if entry.is_file() and safe_name.lower().endswith(".zip"):
            if not zipfile.is_zipfile(entry):
                continue
            items[safe_name] = {
                "name": safe_name,
                "kind": "zip",
                "size_bytes": int(entry.stat().st_size),
                "sha256": cache.digest(entry),
            }
        elif entry.is_dir():
            manifest_p = entry / "snapshot_manifest.json"
            if not manifest_p.is_file() or manifest_p.is_symlink():
                continue
            files_list: list[dict[str, Any]] = []
            total_b = 0
            valid_dir = True
            for dirpath, dirnames, filenames in os.walk(entry):
                dirnames.sort()
                for fn in sorted(filenames):
                    fp = Path(dirpath) / fn
                    if fp.is_symlink():
                        continue
                    rel = fp.relative_to(entry).as_posix()
                    try:
                        assert_safe_archive_member(rel)
                    except SafetyViolationError:
                        valid_dir = False
                        break
                    sz = int(fp.stat().st_size)
                    files_list.append({
                        "rel_path": rel,
                        "bytes": sz,
                        "sha256": cache.digest(fp),
                    })
                    total_b += sz
                if not valid_dir:
                    break
            if not valid_dir or not files_list:
                continue
            files_list.sort(key=lambda item: item["rel_path"])
            tree_sig = hashlib.sha256(
                json.dumps(files_list, sort_keys=True).encode("utf-8")
            ).hexdigest().lower()
            items[safe_name] = {
                "name": safe_name,
                "kind": "dir_snapshot",
                "size_bytes": total_b,
                "sha256": tree_sig,
                "files": files_list,
            }
    return items


def _scan_remote_save_items(
    transport: HandheldTransport,
    remote_saves_dir: str,
    *,
    timeout: int = 60,
) -> tuple[dict[str, dict[str, Any]], int | None, list[dict[str, str]]]:
    """Return snapshots that can be mirrored, free bytes, and backup folders that cannot be mirrored.

    Hashing a large backup folder can outlast one SSH call, so the handheld stops before the timeout, keeps the
    digests it finished in a cache, and is asked again until the scan is complete.
    """
    py = (
        "import contextlib, hashlib, json, os, shutil, time, zipfile\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + """
saves_dir = %s
budget_seconds = %s
started = time.monotonic()
hashed_now = 0

cache_dir = os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip()
cache_dir = os.path.expanduser(cache_dir) if cache_dir else os.path.join(
    os.environ.get("USERPROFILE") or os.path.expanduser("~"), ".ally-companion"
)
cache_path = os.path.join(cache_dir, "snapshot_hashes.json")
old_cache = {}
new_cache = {}
try:
    with open(cache_path, "r", encoding="utf-8") as chf:
        loaded_cache = json.load(chf)
    if isinstance(loaded_cache, dict):
        old_cache = loaded_cache
except (OSError, ValueError):
    old_cache = {}

def save_cache(entries):
    tmp_p = cache_path + "." + str(os.getpid()) + ".tmp"
    try:
        os.makedirs(cache_dir, exist_ok=True)
        with open(tmp_p, "w", encoding="utf-8") as chf:
            json.dump(entries, chf)
        os.replace(tmp_p, cache_path)
    except OSError:
        with contextlib.suppress(OSError):
            os.remove(tmp_p)

def sha256_disk(path):
    global hashed_now
    st = os.stat(path)
    known = old_cache.get(path)
    if isinstance(known, list) and len(known) == 3 and known[:2] == [st.st_size, st.st_mtime_ns]:
        new_cache[path] = known
        return known[2]
    if hashed_now and time.monotonic() - started > budget_seconds:
        save_cache({**old_cache, **new_cache})
        print(json.dumps({"ok": True, "incomplete": True, "hashed": hashed_now}))
        raise SystemExit(0)
    digest = hash_file(path)
    hashed_now += 1
    new_cache[path] = [st.st_size, st.st_mtime_ns, digest]
    return digest

def hash_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            buf = fh.read(65536)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest().lower()

def _safe_islink(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        st = os.lstat(p)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

os.makedirs(saves_dir, exist_ok=True)
disk_free = None
try:
    disk_free = int(shutil.disk_usage(saves_dir).free)
except OSError:
    disk_free = None

items = {}
unsupported = []
for name in sorted(os.listdir(saves_dir)):
    full = os.path.join(saves_dir, name)
    if _safe_islink(full) or name.endswith(".ally-incoming") or name.startswith(".ally-deleting-"):
        continue
    if os.path.isfile(full) and name.lower().endswith(".zip"):
        if not zipfile.is_zipfile(full):
            unsupported.append({"name": name, "kind": "damaged_zip"})
            continue
        items[name] = {
            "name": name,
            "kind": "zip",
            "size_bytes": int(os.path.getsize(full)),
            "sha256": sha256_disk(full),
        }
    elif os.path.isdir(full):
        manifest_p = os.path.join(full, "snapshot_manifest.json")
        kind = "dir_snapshot"
        if not os.path.isfile(manifest_p) or _safe_islink(manifest_p):
            mapping_p = os.path.join(full, "mapping.yaml")
            if not os.path.isfile(mapping_p) or _safe_islink(mapping_p):
                unsupported.append({"name": name, "kind": "incomplete_snapshot"})
                continue
            kind = "ludusavi"
        files_list = []
        total_b = 0
        for r, dirnames, fs in os.walk(full):
            dirnames[:] = sorted(d for d in dirnames if not _safe_islink(os.path.join(r, d)))
            for fn in sorted(fs):
                fp = os.path.join(r, fn)
                if _safe_islink(fp):
                    continue
                rel = os.path.relpath(fp, full).replace("\\\\", "/")
                sz = int(os.path.getsize(fp))
                files_list.append({
                    "rel_path": rel,
                    "bytes": sz,
                    "sha256": sha256_disk(fp),
                })
                total_b += sz
        if files_list:
            files_list.sort(key=lambda item: item["rel_path"])
            tree_sig = hashlib.sha256(
                json.dumps(files_list, sort_keys=True).encode("utf-8")
            ).hexdigest().lower()
            items[name] = {
                "name": name,
                "kind": kind,
                "size_bytes": total_b,
                "sha256": tree_sig,
                "files": files_list,
            }

if new_cache != old_cache:
    save_cache(new_cache)
print(json.dumps({"ok": True, "disk_free": disk_free, "items": items, "unsupported": unsupported}))
""" % (json.dumps(remote_saves_dir), repr(max(5, int(timeout) - 20)))  # noqa: UP031
    )

    while True:
        res = transport.run_python(py, timeout=timeout)
        parsed = parse_remote_json_result(res, "Could not scan handheld Saves backup folder.", require_ok=True)
        if not parsed.get("incomplete"):
            break
        if json_int(parsed.get("hashed"), "hashed files") < 1:
            raise SafetyViolationError("The handheld could not make progress reading its save backups.")
    raw_items = parsed.get("items") if isinstance(parsed.get("items"), dict) else {}
    clean_items: dict[str, dict[str, Any]] = {}
    unusable: list[dict[str, str]] = []
    for raw_name, meta in raw_items.items():
        if not isinstance(meta, dict):
            continue
        if meta.get("kind") == "ludusavi" and not _is_usable_ludusavi_entry(str(raw_name), meta):
            # Ludusavi chooses these names, so one odd name must not stop every other backup from syncing.
            unusable.append({"name": str(raw_name), "kind": "ludusavi"})
            continue
        safe_name = validate_single_folder_name(str(raw_name), "remote save backup name")
        json_int(meta.get("size_bytes"), f"size of {safe_name}")
        if meta.get("kind") in ("dir_snapshot", "ludusavi"):
            files = meta.get("files")
            if not isinstance(files, list) or not all(isinstance(fentry, dict) for fentry in files):
                raise SafetyViolationError(f"The handheld did not list the files in {safe_name} correctly. Sync again.")
            for fentry in files:
                assert_safe_archive_member(str(fentry.get("rel_path") or ""))
                json_int(fentry.get("bytes"), f"file size in {safe_name}")
        clean_items[safe_name] = dict(meta)
    raw_unsupported = parsed.get("unsupported")
    unsupported = [
        {"name": str(u.get("name") or ""), "kind": str(u.get("kind") or "")}
        for u in (raw_unsupported if isinstance(raw_unsupported, list) else [])
        if isinstance(u, dict)
    ]
    unsupported.extend(unusable)
    raw_free = parsed.get("disk_free")
    disk_free = json_int(raw_free, "free disk space") if raw_free is not None else None
    return clean_items, disk_free, unsupported


AUTO_HERE_FILE = "auto_backup_here.json"
LUDUSAVI_MIRROR_FOLDER = "Ludusavi"
_LUDUSAVI_INCOMING_FOLDER = "Ludusavi.incoming"


def _is_usable_ludusavi_entry(name: str, meta: dict[str, Any]) -> bool:
    try:
        validate_single_folder_name(name, "Ludusavi game folder")
        for fentry in meta.get("files") or []:
            assert_safe_archive_member(str(fentry.get("rel_path") or ""))
    except (SafetyViolationError, AttributeError):
        return False
    return True


def _local_io(path: Path) -> Path:
    """Return a path that Windows accepts even when it is longer than 260 characters."""
    return Path(win_long_path(str(path))) if os.name == "nt" else path


def _scan_local_ludusavi(mirror_dir: Path, hash_cache_path: Path) -> dict[str, dict[str, dict[str, Any]]]:
    """Return ``{game: {relative path: {"bytes", "sha256"}}}`` for every complete mirrored game."""
    games: dict[str, dict[str, dict[str, Any]]] = {}
    if not mirror_dir.is_dir() or mirror_dir.is_symlink():
        return games
    cache = _LocalHashCache(hash_cache_path)
    for entry in sorted(mirror_dir.iterdir(), key=lambda p: p.name):
        if entry.is_symlink() or not (entry / "mapping.yaml").is_file():
            continue
        root = _local_io(entry)
        files: dict[str, dict[str, Any]] = {}
        for dirpath, _dirnames, filenames in os.walk(root):
            for fn in filenames:
                fp = Path(dirpath) / fn
                if fn == ".DS_Store" or fp.is_symlink():
                    continue
                files[fp.relative_to(root).as_posix()] = {"bytes": fp.stat().st_size, "sha256": cache.digest(fp)}
        games[entry.name] = files
    cache.save()
    return games


def _mapping_last(rel_path: str) -> tuple[bool, str]:
    # Ludusavi treats a folder as a backup once mapping.yaml exists, so that file is always written last.
    return (rel_path == "mapping.yaml", rel_path)


def _remove_tree(path: Path) -> None:
    if _local_io(path).exists():
        shutil.rmtree(_local_io(path))


# One file on its own takes about a second, because it opens a new connection. Saves are mostly small files.
_SMALL_FILE_BYTES = 1024 * 1024
_BATCH_BYTES = 8 * 1024 * 1024
_BATCH_FILES = 400
_UPLOADS_AT_ONCE = 4


class _SmallFileReader:
    """Read small files from the handheld in batches, in the order they will be asked for."""

    def __init__(self, transport: HandheldTransport, plan: list[tuple[str, int]]) -> None:
        self._transport = transport
        self._plan = [(path, size) for path, size in plan if size <= _SMALL_FILE_BYTES]
        self._place = {path: n for n, (path, _) in enumerate(self._plan)}
        self._ready: dict[str, bytes] = {}

    def read(self, path: str) -> bytes | None:
        """Return the file, or None when it has to be fetched on its own. The caller checks what is in it."""
        if path in self._place and path not in self._ready:
            self._ready = self._fetch(self._place[path])
        return self._ready.pop(path, None)

    def _fetch(self, start: int) -> dict[str, bytes]:
        paths: list[str] = []
        total = 0
        for path, size in self._plan[start : start + _BATCH_FILES]:
            total += size
            if paths and total > _BATCH_BYTES:
                break
            paths.append(path)
        script = (
            "import base64, json, os\n"
            + REMOTE_WIN_LONG_PATH_PREAMBLE
            + "\nenable_remote_win_long_paths()\n"
            + f"paths = json.loads({json.dumps(json.dumps(paths))})\nmost = {_SMALL_FILE_BYTES}\n"
            + """
found = {}
for n, p in enumerate(paths):
    try:
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        with open(p, "rb") as fh:
            data = fh.read(most + 1)
        if len(data) <= most:
            found[str(n)] = base64.b64encode(data).decode("ascii")
    except OSError:
        pass
print(json.dumps(found))
"""
        )
        res = self._transport.run_python(script, timeout=120)
        try:
            if res.ok:
                found = json.loads(res.stdout)
                return {paths[int(n)]: base64.b64decode(text, validate=True) for n, text in found.items()}
        except (ValueError, IndexError, TypeError, AttributeError, binascii.Error):
            pass
        self._place = {}  # Batches do not work here, so do not wait for another one before every file.
        return {}


def _fetch_file(
    transport: HandheldTransport,
    reader: _SmallFileReader,
    remote_path: str,
    local_path: Path,
    *,
    chunk_size: int,
    progress_cb: Any = None,
) -> dict[str, Any]:
    data = reader.read(remote_path)
    if data is None:
        return transport.download_file(remote_path, local_path, chunk_size=chunk_size, progress_cb=progress_cb)
    write_bytes_atomic(local_path, data, mode=None)
    return {"ok": True}


def _upload_checked(
    transport: HandheldTransport,
    files: list[tuple[Path, str, str, int]],
    *,
    chunk_size: int,
    on_bytes: Any,
    watch: Any = None,
) -> None:
    """Send ``(local path, remote path, SHA-256, size)`` several at a time. Stops at the first one that fails.

    ``watch`` only lets Stop end a transfer that is under way. Several run at once, so it counts nothing.
    """

    def send(item: tuple[Path, str, str, int]) -> int:
        local, remote, exp_sha, size = item
        res = transport.upload_file(local, remote, chunk_size=chunk_size, progress_cb=watch)
        reported = str(res.get("sha256") or "").lower()
        if not res.get("ok") or reported != exp_sha:
            raise SafetyViolationError(
                str(res.get("error") or f"SHA-256 mismatch uploading {local.name} ({reported} vs {exp_sha}).")
            )
        return size

    with ThreadPoolExecutor(max_workers=_UPLOADS_AT_ONCE) as pool:
        futures = [pool.submit(send, item) for item in files]
        try:
            for future in as_completed(futures):
                on_bytes(future.result())
        finally:
            for future in futures:
                future.cancel()


def _keep_earlier_copy(device_dir: Path, folder: str, name: str) -> None:
    """Move this computer's copy of a backup to a dated folder before another version takes its place.

    A handheld that was reset makes backups of its fresh saves. They must not push out the only copy of the old ones,
    so an earlier version goes only when it is older than 30 days, or when there are 20 newer ones. Three always stay.
    """
    earlier = device_dir / f"{folder}.previous"
    undated = earlier / name  # how version 1.0.0 kept the one before
    if _local_io(undated).is_dir() and not re.fullmatch(r"\d{8}-\d{6}(?:-\d+)?", name):
        made = datetime.fromtimestamp(_local_io(undated).stat().st_mtime).astimezone().strftime("%Y%m%d-%H%M%S")
        _move_aside(undated, earlier, made, name)
    _move_aside(device_dir / folder / name, earlier, datetime.now().astimezone().strftime("%Y%m%d-%H%M%S"), name)
    kept = sorted((d for d in _local_io(earlier).iterdir() if _local_io(d / name).exists()), key=lambda d: d.name, reverse=True)
    limit = (datetime.now().astimezone() - timedelta(days=30)).strftime("%Y%m%d-%H%M%S")
    for number, dated in enumerate(kept):
        if number >= 3 and (number >= 20 or dated.name < limit):
            with contextlib.suppress(OSError):
                _remove_tree(dated / name)
                dated.rmdir()  # only when no other backup of that moment is in it


def _move_aside(current: Path, earlier: Path, stamp: str, name: str) -> None:
    target, number = earlier / stamp / name, 1
    while _local_io(target).exists():
        number += 1
        target = earlier / f"{stamp}-{number}" / name
    _local_io(target.parent).mkdir(parents=True, exist_ok=True)
    os.replace(_local_io(current), _local_io(target))


def _download_ludusavi_game(
    transport: HandheldTransport,
    reader: _SmallFileReader,
    *,
    name: str,
    wanted: dict[str, dict[str, Any]],
    have: dict[str, dict[str, Any]],
    remote_game_dir: str,
    device_dir: Path,
    chunk_size: int,
    on_bytes: Any,
    within_file: Any = None,
) -> int:
    """Assemble the new version beside the mirror, check every file, then swap it in.

    The mirror is replaced only by a complete copy, and the version it replaces is kept.
    """
    current = device_dir / LUDUSAVI_MIRROR_FOLDER / name
    incoming = device_dir / _LUDUSAVI_INCOMING_FOLDER / name
    _remove_tree(incoming)
    fetched = 0
    try:
        for rel in sorted(wanted, key=_mapping_last):
            exp_sha = str(wanted[rel]["sha256"]).lower()
            dst = incoming / Path(*rel.split("/"))
            dst_io = _local_io(dst)
            if have.get(rel, {}).get("sha256") == exp_sha:
                dst_io.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(_local_io(current / Path(*rel.split("/"))), dst_io)
            else:
                res = _fetch_file(
                    transport,
                    reader,
                    _join_remote_path(remote_game_dir, *rel.split("/")),
                    dst,
                    chunk_size=chunk_size,
                    progress_cb=within_file,
                )
                if not res.get("ok") or not dst_io.is_file():
                    raise SafetyViolationError(str(res.get("error") or f"Download failed for {name}/{rel}."))
                size = int(dst_io.stat().st_size)
                fetched += size
                on_bytes(size)
            if sha256_file(dst_io).lower() != exp_sha:
                raise SafetyViolationError(
                    f"{name}/{rel} changed or was damaged while it was copied. The earlier copy was kept; sync again."
                )
    except BaseException:
        with contextlib.suppress(OSError):
            _remove_tree(incoming)
        raise

    _local_io(current).parent.mkdir(parents=True, exist_ok=True)
    if _local_io(current).exists():
        _keep_earlier_copy(device_dir, LUDUSAVI_MIRROR_FOLDER, name)
    os.replace(_local_io(incoming), _local_io(current))
    return fetched


def _upload_ludusavi_game(
    transport: HandheldTransport,
    *,
    name: str,
    files: dict[str, dict[str, Any]],
    remote_saves_dir: str,
    mirror_dir: Path,
    chunk_size: int,
    timeout: int,
    on_bytes: Any,
    watch: Any = None,
) -> int:
    """Copy a game the handheld no longer has into a temporary folder, then give it its real name."""
    remote_tmp = _join_remote_path(remote_saves_dir, f"{name}.ally-incoming")
    items = [
        (
            mirror_dir / name / Path(*rel.split("/")),
            _join_remote_path(remote_tmp, *rel.split("/")),
            str(files[rel]["sha256"]).lower(),
            int(files[rel]["bytes"]),
        )
        for rel in sorted(files, key=_mapping_last)
    ]
    sent = sum(item[3] for item in items)
    for group in (items[:-1], items[-1:]):
        _upload_checked(transport, group, chunk_size=chunk_size, on_bytes=on_bytes, watch=watch)
    src = json.dumps(remote_tmp)
    dst = json.dumps(_join_remote_path(remote_saves_dir, name))
    # os.rename refuses an existing folder on Windows, so a backup made meanwhile is never overwritten.
    py = (
        "import json, os\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + f"src, dst = {src}, {dst}\n"
        + "ok = not os.path.lexists(dst)\n"
        + "if ok:\n    os.rename(src, dst)\n"
        + "print(json.dumps({'ok': ok, 'error': '' if ok else 'A backup with this name now exists.'}))\n"
    )
    parse_remote_json_result(
        transport.run_python(py, timeout=timeout), f"Could not finish restoring {name} on the handheld.", require_ok=True
    )
    return sent


def sync_save_snapshots(
    transport: HandheldTransport,
    *,
    cfg: CompanionConfig | None = None,
    device_key: str = "",
    preferred_data_root: str = "",
    remote_saves_dir_override: str = "",
    config_directory: Path | None = None,
    dry_run: bool = False,
    safety_buffer_bytes: int = SAFETY_SPACE_BUFFER_BYTES,
    chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
    progress: Any | None = None,
    timeout: int = 120,
    direction: str = "both",
) -> dict[str, Any]:
    """Copy missing save backups between the handheld and this computer, and check every file by its SHA-256.

    ``direction`` is "to_computer", "to_handheld" or "both".
    """
    if direction not in ("both", "to_computer", "to_handheld"):
        raise SafetyViolationError("Choose where the backups should be copied to.")
    active_cfg = cfg or (load_config() if config_directory is None else CompanionConfig())
    _assert_not_local_handheld_self_sync(active_cfg, transport, remote_saves_dir_override)
    eff_key = _slugify_device_key(device_key) if device_key.strip() else resolve_device_sync_key(active_cfg)
    local_saves_dir = (
        synced_device_dir(device_key=eff_key, cfg=active_cfg, config_directory=config_directory) / "Saves"
    )

    if remote_saves_dir_override.strip():
        remote_saves_dir = _validate_remote_dir_override(remote_saves_dir_override)
    else:
        eff_root_pref = preferred_data_root.strip() or active_cfg.data_root.strip()
        env = discover_environment(transport, preferred_data_root=eff_root_pref)
        if not env.backup_root:
            raise SafetyViolationError("The handheld has no folder for save backups yet, and none could be chosen.")
        remote_saves_dir = _validate_remote_dir_override(_join_remote_path(env.backup_root, "Saves"))

    def _say(message: str) -> None:
        if hasattr(progress, "raise_if_cancelled"):
            progress.raise_if_cancelled()
        if hasattr(progress, "update"):
            progress.update(message=message)

    _say("Comparing the save backups on both sides")
    remote_items, remote_free, unsupported_items = _scan_remote_save_items(
        transport, remote_saves_dir, timeout=timeout
    )
    local_items = _scan_local_save_items(local_saves_dir, local_saves_dir.parent / "snapshot_hashes.json")
    device_dir = local_saves_dir.parent
    ludusavi_dir = device_dir / LUDUSAVI_MIRROR_FOLDER
    ludusavi_local = _scan_local_ludusavi(ludusavi_dir, device_dir / "ludusavi_hashes.json")
    ludusavi_remote = {
        name: {str(f["rel_path"]): f for f in remote_items[name]["files"]}
        for name in sorted(remote_items)
        if remote_items[name].get("kind") == "ludusavi"
    }
    for name in ludusavi_remote:
        del remote_items[name]
    warnings: list[str] = []
    ludusavi_names = [u["name"] for u in unsupported_items if u["kind"] == "ludusavi"]
    if ludusavi_names:
        warnings.append(
            f"{len(ludusavi_names)} Ludusavi game backup(s) have names this computer cannot store and were not copied: "
            f"{', '.join(ludusavi_names[:10])}{'...' if len(ludusavi_names) > 10 else ''}."
        )
    other_names = [u["name"] for u in unsupported_items if u["kind"] != "ludusavi"]
    if other_names:
        warnings.append(
            f"{len(other_names)} unfinished or damaged backup(s) were not copied: {', '.join(other_names[:10])}."
        )

    to_download = [name for name in sorted(remote_items) if name not in local_items]
    to_upload = [name for name in sorted(local_items) if name not in remote_items]
    if direction == "to_computer":
        to_upload = []
    elif direction == "to_handheld":
        to_download = []
    # What a clean-up removed on one side does not come back from the other by itself.
    to_download = [name for name in to_download if name not in removed_automatic_copies(device_dir)]
    if direction == "both" and any(name.startswith("Auto_") for name in to_upload):
        from .features.auto_runs import read_state

        gone_there = set(read_state(transport)["done"]["removed"])
        to_upload = [name for name in to_upload if name not in gone_there]

    already_synced: list[str] = []
    conflicts: list[dict[str, str]] = []
    replaced_here: list[str] = []
    for common_name in sorted(set(remote_items) & set(local_items)):
        r_sha = str(remote_items[common_name].get("sha256") or "").lower()
        l_sha = str(local_items[common_name].get("sha256") or "").lower()
        if r_sha and r_sha == l_sha:
            already_synced.append(common_name)
        elif direction == "to_computer" and r_sha:
            # A backup never changes after it was made, so one of the two is damaged. The copy here is kept as well.
            to_download.append(common_name)
            replaced_here.append(common_name)
        else:
            conflicts.append({
                "name": common_name,
                "local_sha256": l_sha,
                "remote_sha256": r_sha,
                "reason": "Same archive name exists on both devices with different SHA-256 digests; skipped overwrite.",
            })

    def _digests(files: dict[str, dict[str, Any]]) -> dict[str, str]:
        return {rel: str(f.get("sha256") or "").lower() for rel, f in files.items()}

    ludusavi_download: list[str] = []
    for name, files in ludusavi_remote.items():
        if _digests(files) == _digests(ludusavi_local.get(name, {})):
            already_synced.append(name)
        else:
            ludusavi_download.append(name)
    taken = {n.lower() for n in [*ludusavi_remote, *remote_items, *(u["name"] for u in unsupported_items)]}
    ludusavi_upload = [name for name in ludusavi_local if name.lower() not in taken]
    if direction == "to_computer":
        ludusavi_upload = []
    elif direction == "to_handheld":
        ludusavi_download = []

    upload_bytes_needed = sum(int(local_items[name].get("size_bytes") or 0) for name in to_upload)
    upload_bytes_needed += sum(int(f["bytes"]) for name in ludusavi_upload for f in ludusavi_local[name].values())
    download_bytes_needed = sum(int(remote_items[name].get("size_bytes") or 0) for name in to_download)
    # A new version is assembled in full before it replaces the old one, so unchanged files need space too.
    local_bytes_needed = download_bytes_needed
    for name in ludusavi_download:
        have = _digests(ludusavi_local.get(name, {}))
        for rel, f in ludusavi_remote[name].items():
            local_bytes_needed += int(f["bytes"])
            if have.get(rel) != str(f["sha256"]).lower():
                download_bytes_needed += int(f["bytes"])

    if upload_bytes_needed > 0 and remote_free is not None:
        space = SpaceCheck(
            required_bytes=upload_bytes_needed,
            buffer_bytes=max(0, int(safety_buffer_bytes)),
            available_bytes=max(0, int(remote_free)),
        )
        if not space.ok:
            need_gib = (space.required_bytes + space.buffer_bytes) / (1024**3)
            avail_gib = space.available_bytes / (1024**3)
            raise SafetyViolationError(
                f"Not enough free space on the handheld for the save backups: this needs {need_gib:.2f} GiB (some of that is kept spare), and {avail_gib:.2f} GiB is free."
            )

    if local_bytes_needed > 0:
        probe_local = local_saves_dir
        while not probe_local.exists() and probe_local.parent != probe_local:
            probe_local = probe_local.parent
        try:
            local_free = int(shutil.disk_usage(probe_local).free)
        except OSError:
            local_free = None
        if local_free is not None:
            local_space = SpaceCheck(
                required_bytes=local_bytes_needed,
                buffer_bytes=max(0, int(safety_buffer_bytes)),
                available_bytes=max(0, local_free),
            )
            if not local_space.ok:
                need_gib = (local_space.required_bytes + local_space.buffer_bytes) / (1024**3)
                avail_gib = local_space.available_bytes / (1024**3)
                raise SafetyViolationError(
                    f"Not enough free space on this computer for the save backups: this needs {need_gib:.2f} GiB (some of that is kept spare), and {avail_gib:.2f} GiB is free."
                )

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "device_key": eff_key,
            "remote_saves_dir": remote_saves_dir,
            "local_saves_dir": str(local_saves_dir),
            "local_ludusavi_dir": str(ludusavi_dir),
            "downloaded": to_download + ludusavi_download,
            "uploaded": to_upload + ludusavi_upload,
            "already_synced": already_synced,
            "conflicts": conflicts,
            "unsupported_items": unsupported_items,
            "warnings": warnings,
            "bytes_downloaded": download_bytes_needed,
            "bytes_uploaded": upload_bytes_needed,
        }

    local_saves_dir.mkdir(parents=True, exist_ok=True)
    for name in replaced_here:
        _keep_earlier_copy(device_dir, local_saves_dir.name, name)
    total_transfer_bytes = download_bytes_needed + upload_bytes_needed
    bytes_completed = 0
    count = len(to_download) + len(to_upload) + len(ludusavi_download) + len(ludusavi_upload)

    def _advance(size: int) -> None:
        nonlocal bytes_completed
        bytes_completed += size
        notify_transfer_progress(progress, bytes_completed, total_transfer_bytes)

    def _within_file(done: int, _total: int) -> None:
        notify_transfer_progress(progress, bytes_completed + done, total_transfer_bytes)

    def _watch(_done: int, _total: int) -> None:
        """Several files are sent at once, so this counts nothing. It only lets Stop end them."""

    if hasattr(progress, "is_cancelled"):
        _within_file.is_cancelled = _watch.is_cancelled = progress.is_cancelled  # type: ignore[attr-defined]

    def _files_of(name: str) -> list[dict[str, Any]]:
        return sorted(
            remote_items[name].get("files") or [],
            key=lambda f: (1 if str(f.get("rel_path")) == "snapshot_manifest.json" else 0, str(f.get("rel_path"))),
        )

    plan: list[tuple[str, int]] = []
    for name in to_download:
        if str(remote_items[name].get("kind") or "zip") == "zip":
            plan.append((_join_remote_path(remote_saves_dir, name), int(remote_items[name].get("size_bytes") or 0)))
        else:
            plan += [
                (_join_remote_path(remote_saves_dir, name, *str(f["rel_path"]).split("/")), int(f["bytes"]))
                for f in _files_of(name)
            ]
    for name in ludusavi_download:
        have = _digests(ludusavi_local.get(name, {}))
        plan += [
            (_join_remote_path(remote_saves_dir, name, *rel.split("/")), int(ludusavi_remote[name][rel]["bytes"]))
            for rel in sorted(ludusavi_remote[name], key=_mapping_last)
            if have.get(rel) != str(ludusavi_remote[name][rel]["sha256"]).lower()
        ]
    reader = _SmallFileReader(transport, plan)
    if count:
        _say(f"Copying {count} save {'backup' if count == 1 else 'backups'}")

    downloaded_records: list[dict[str, Any]] = []
    for name in to_download:
        meta = remote_items[name]
        kind = str(meta.get("kind") or "zip")
        if kind == "zip":
            remote_p = _join_remote_path(remote_saves_dir, name)
            local_p = local_saves_dir / name
            exp_sha = str(meta.get("sha256") or "").lower()
            dl_res = _fetch_file(
                transport, reader, remote_p, local_p, chunk_size=chunk_size, progress_cb=_within_file
            )
            if not dl_res.get("ok") or not local_p.is_file():
                local_p.unlink(missing_ok=True)
                raise SafetyViolationError(
                    str(dl_res.get("error") or f"Download failed mirroring save archive {name} from handheld.")
                )
            act_sha = sha256_file(local_p).lower()
            if act_sha != exp_sha:
                local_p.unlink(missing_ok=True)
                raise SafetyViolationError(f"The save backup {name} did not arrive complete, so the copy was removed. Sync again.")
            sz = int(local_p.stat().st_size)
            _advance(sz)
            downloaded_records.append({"name": name, "kind": "zip", "bytes": sz, "sha256": act_sha})
        else:
            snap_dst = local_saves_dir / name
            snap_bytes = 0
            for fentry in _files_of(name):
                rel = assert_safe_archive_member(str(fentry.get("rel_path") or ""))
                exp_sha = str(fentry.get("sha256") or "").lower()
                rem_fp = _join_remote_path(remote_saves_dir, name, *rel.split("/"))
                loc_fp = snap_dst / Path(*rel.split("/"))
                dl_res = _fetch_file(
                    transport, reader, rem_fp, loc_fp, chunk_size=chunk_size, progress_cb=_within_file
                )
                if not dl_res.get("ok") or not loc_fp.is_file():
                    loc_fp.unlink(missing_ok=True)
                    raise SafetyViolationError(
                        str(dl_res.get("error") or f"Download failed for snapshot file {name}/{rel}.")
                    )
                act_sha = sha256_file(loc_fp).lower()
                if act_sha != exp_sha:
                    loc_fp.unlink(missing_ok=True)
                    raise SafetyViolationError(
                        f"A file in the save backup {name} did not arrive complete, so the copy was removed. Sync again."
                    )
                sz = int(loc_fp.stat().st_size)
                snap_bytes += sz
                _advance(sz)
            downloaded_records.append({
                "name": name,
                "kind": "dir_snapshot",
                "bytes": snap_bytes,
                "sha256": str(meta.get("sha256") or ""),
            })

    uploaded_records: list[dict[str, Any]] = []
    for name in to_upload:
        meta = local_items[name]
        kind = str(meta.get("kind") or "zip")
        if kind == "zip":
            local_p = local_saves_dir / name
            remote_p = _join_remote_path(remote_saves_dir, name)
            exp_sha = str(meta.get("sha256") or "").lower()
            up_res = transport.upload_file(local_p, remote_p, chunk_size=chunk_size, progress_cb=_within_file)
            rep_sha = str(up_res.get("sha256") or "").lower()
            if not up_res.get("ok") or rep_sha != exp_sha:
                raise SafetyViolationError(f"The save backup {name} did not reach the handheld complete. Sync again.")
            sz = int(local_p.stat().st_size)
            _advance(sz)
            uploaded_records.append({"name": name, "kind": "zip", "bytes": sz, "sha256": exp_sha})
        else:
            files_list = list(meta.get("files") or [])
            ordered_files = sorted(
                files_list,
                key=lambda f: (1 if str(f.get("rel_path")) == "snapshot_manifest.json" else 0, str(f.get("rel_path"))),
            )
            sending: list[tuple[Path, str, str, int]] = []
            for fentry in ordered_files:
                rel = assert_safe_archive_member(str(fentry.get("rel_path") or ""))
                sending.append((
                    local_saves_dir / name / Path(*rel.split("/")),
                    _join_remote_path(remote_saves_dir, name, *rel.split("/")),
                    str(fentry.get("sha256") or "").lower(),
                    int(fentry.get("bytes") or 0),
                ))
            # The manifest makes a folder count as a backup, so it goes only after everything else has arrived.
            for group in (sending[:-1], sending[-1:]):
                _upload_checked(transport, group, chunk_size=chunk_size, on_bytes=_advance, watch=_watch)
            uploaded_records.append({
                "name": name,
                "kind": "dir_snapshot",
                "bytes": sum(item[3] for item in sending),
                "sha256": str(meta.get("sha256") or ""),
            })

    for name in ludusavi_download:
        fetched = _download_ludusavi_game(
            transport,
            reader,
            name=name,
            wanted=ludusavi_remote[name],
            have=ludusavi_local.get(name, {}),
            remote_game_dir=_join_remote_path(remote_saves_dir, name),
            device_dir=device_dir,
            chunk_size=chunk_size,
            on_bytes=_advance,
            within_file=_within_file,
        )
        downloaded_records.append({"name": name, "kind": "ludusavi", "bytes": fetched})
    for name in ludusavi_upload:
        sent = _upload_ludusavi_game(
            transport,
            name=name,
            files=ludusavi_local[name],
            remote_saves_dir=remote_saves_dir,
            mirror_dir=ludusavi_dir,
            chunk_size=chunk_size,
            timeout=timeout,
            on_bytes=_advance,
            watch=_watch,
        )
        uploaded_records.append({"name": name, "kind": "ludusavi", "bytes": sent})

    return {
        "ok": True,
        "dry_run": False,
        "device_key": eff_key,
        "remote_saves_dir": remote_saves_dir,
        "local_saves_dir": str(local_saves_dir),
        "local_ludusavi_dir": str(ludusavi_dir),
        "downloaded": [r["name"] for r in downloaded_records],
        "uploaded": [r["name"] for r in uploaded_records],
        "downloaded_details": downloaded_records,
        "uploaded_details": uploaded_records,
        "already_synced": already_synced,
        "conflicts": conflicts,
        "unsupported_items": unsupported_items,
        "warnings": warnings,
        "bytes_downloaded": sum(int(r["bytes"]) for r in downloaded_records),
        "bytes_uploaded": sum(int(r["bytes"]) for r in uploaded_records),
    }


def _this_computers_saves(cfg: CompanionConfig, config_directory: Path | None) -> tuple[Path, Path]:
    device_dir = synced_device_dir(device_key=resolve_device_sync_key(cfg), cfg=cfg, config_directory=config_directory)
    return device_dir / "Saves", device_dir / LUDUSAVI_MIRROR_FOLDER


def removed_automatic_copies(device_dir: Path) -> set[str]:
    """Automatic backups that the clean-up on this computer removed."""
    with contextlib.suppress(OSError, ValueError, AttributeError, TypeError):
        return set(json.loads((device_dir / AUTO_HERE_FILE).read_text(encoding="utf-8")).get("removed") or [])
    return set()


def copies_on_this_computer(
    listing: dict[str, Any], *, cfg: CompanionConfig, config_directory: Path | None = None
) -> dict[str, Any]:
    """Say for every backup on the handheld whether this computer has it too: "yes", "different" or "no".

    Quick, because it reads no saves: a copied backup gets its manifest last and keeps its size, and every new backup
    of a game changes the game's mapping file.
    """
    saves_dir, games_dir = _this_computers_saves(cfg, config_directory)
    on_handheld: set[str] = set()
    state: dict[str, str] = {}
    marks: dict[str, str] = {}
    removed = removed_automatic_copies(saves_dir.parent)
    for snap in listing.get("snapshots") or []:
        name = str(snap.get("snapshot_id") or "")
        on_handheld.add(name)
        if snap.get("kind") == "ludusavi":
            marks = {str(game): str(mark) for game, mark in (snap.get("marks") or {}).items()}
            here = {}
            for game in snap.get("games") or []:
                mapping = _local_io(games_dir / str(game) / "mapping.yaml")
                with contextlib.suppress(OSError, ValueError):
                    here[game] = hashlib.sha256(mapping.read_bytes()).hexdigest()
            same = [game for game in here if here[game] == marks.get(str(game))]
            state[name] = "yes" if len(same) == len(snap.get("games") or []) else "different" if here else "no"
        elif name not in removed:
            state[name] = _copy_state(saves_dir / name, snap)
    only_here = 0
    with contextlib.suppress(OSError):
        only_here += sum(
            1 for p in saves_dir.iterdir()
            if p.name not in on_handheld and not p.name.startswith(".ally-deleting-") and (p.suffix.lower() == ".zip" or (p / "snapshot_manifest.json").is_file())
        )
    with contextlib.suppress(OSError):
        only_here += sum(1 for p in games_dir.iterdir() if p.name not in marks and (p / "mapping.yaml").is_file())
    return {"state": state, "only_here": only_here, "folder": str(saves_dir.parent)}


def _copy_state(copied: Path, snap: dict[str, Any]) -> str:
    """A copy with another size than the backup is damaged. Copying again replaces it."""
    try:
        if copied.is_file():
            size = _local_io(copied).stat().st_size
        elif (copied / "snapshot_manifest.json").is_file():
            size = 0
            for folder, _dirs, files in os.walk(_local_io(copied)):
                size += sum(os.path.getsize(os.path.join(folder, f)) for f in files)
        else:
            return "no"
    except OSError:
        return "no"
    expected = snap.get("archive_bytes")
    return "yes" if expected is None or size == int(expected) else "different"


def delete_copy_on_this_computer(name: str, *, cfg: CompanionConfig, config_directory: Path | None = None) -> bool:
    """Delete this computer's copy of one backup. False when there is none."""
    if validate_single_folder_name(name, "backup name") != name:
        return False
    copied = _this_computers_saves(cfg, config_directory)[0] / name
    with contextlib.suppress(OSError):  # what an earlier attempt could not finish
        for left in copied.parent.glob(".ally-deleting-*"):
            _remove_tree(left)
    if copied.is_symlink():
        return False
    if copied.is_file() and copied.suffix.lower() == ".zip":
        copied.unlink()
        return True
    if not (copied / "snapshot_manifest.json").is_file():
        return False
    gone = copied.with_name(f".ally-deleting-{copied.name}")
    _remove_tree(gone)
    copied.rename(gone)
    _remove_tree(gone)
    return True


def run_full_companion_sync(
    transport: HandheldTransport,
    *,
    cfg: CompanionConfig | None = None,
    device_key: str = "",
    config_directory: Path | None = None,
    remote_config_dir_override: str = "",
    remote_saves_dir_override: str = "",
    include_saves: bool = True,
    overview_snapshot: dict[str, Any] | None = None,
    progress: Any | None = None,
    timeout: int = 120,
) -> dict[str, Any]:
    """Execute bidirectional LWW preference sync, optional SHA-256 save mirroring, and offline cache refresh."""
    active_cfg = cfg or (load_config() if config_directory is None else CompanionConfig())
    _assert_not_local_handheld_self_sync(active_cfg, transport, remote_config_dir_override)
    if include_saves:
        _assert_not_local_handheld_self_sync(active_cfg, transport, remote_saves_dir_override)
    state_result = sync_bidirectional_state(
        transport,
        cfg=active_cfg,
        device_key=device_key,
        config_directory=config_directory,
        remote_config_dir_override=remote_config_dir_override,
        timeout=min(30, max(10, timeout)),
    )
    eff_key = state_result["device_key"]

    saves_result: dict[str, Any] | None = None
    if include_saves:
        saves_result = sync_save_snapshots(
            transport,
            cfg=active_cfg,
            device_key=eff_key,
            remote_saves_dir_override=remote_saves_dir_override,
            config_directory=config_directory,
            progress=progress,
            timeout=timeout,
        )

    cache_path: str = ""
    if isinstance(overview_snapshot, dict):
        saved_p = save_cached_handheld_snapshot(
            overview_snapshot,
            device_key=eff_key,
            cfg=active_cfg,
            config_directory=config_directory,
            extra_sections={
                "activity_journal": state_result["activity_journal"],
                "mirrored_saves": saves_result if saves_result is not None else {},
            },
        )
        cache_path = str(saved_p)

    return {
        "ok": True,
        "device_key": eff_key,
        "synced_at": state_result["synced_at"],
        "preferences": state_result,
        "saves": saves_result,
        "cached_snapshot_path": cache_path,
    }
