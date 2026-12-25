"""User configuration management for Ally Companion."""

from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import sys
import threading
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from .safety import (
    MOD_ADAPTER_ALIASES as _ADAPTER_ALIASES,
)
from .safety import (
    SafetyViolationError,
    assert_safe_windows_target,
    sanitize_ssh_field,
    write_json_atomic,
)
from .themes import clean_appearance

ALLOWED_OPTIONAL_FEATURE_IDS = frozenset({
    "saves",
    "playtime",
    "mods",
    "emulation",
    "streaming",
    "phone_companion",
    "remote_tailscale",
})


def _normalize_feature_list(raw: Any) -> list[str]:
    if not isinstance(raw, (list, tuple, set, frozenset)):
        return []
    out: set[str] = set()
    for item in raw:
        clean = str(item or "").strip().lower()
        if clean in ALLOWED_OPTIONAL_FEATURE_IDS:
            out.add(clean)
    return sorted(out)


def _slugify_id(raw: str, fallback: str = "handheld") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (raw or "").strip().lower()).strip("-")
    return slug[:48] if slug else fallback


def sanitize_ssh_key_path(raw: str) -> str:
    cleaned = (raw or "").strip()
    if len(cleaned) >= 2 and ((cleaned[0] == cleaned[-1] == '"') or (cleaned[0] == cleaned[-1] == "'")):
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        return ""
    if cleaned.startswith("-"):
        raise SafetyViolationError(f"SSH key path cannot start with '-': {cleaned!r}")
    if "$(" in cleaned or any(ord(ch) < 32 or ch in ';|&`<>"' for ch in cleaned):
        raise SafetyViolationError(f"SSH key path contains unsupported characters: {cleaned!r}")
    return cleaned


_sanitize_ssh_key_path = sanitize_ssh_key_path


@dataclass
class CompanionConfig:
    mode: str = "remote_ssh"  # "remote_ssh" (default pairing computer) | "local_handheld" | "auto"
    host: str = ""
    ssh_user: str = ""
    ssh_key: str = ""
    port: int = 22
    data_root: str = ""
    nexus_api_key: str = ""
    excluded_games: list[str] | None = None
    xbox_remote_play_client: str = "xbox_app"  # "xbox_app" | "better_xcloud" | "greenlight"
    pc_streaming_host: str = ""
    custom_emulation_root: str = ""
    hidden_features: list[str] = field(default_factory=list)
    enabled_features: list[str] = field(default_factory=list)
    mobile_enabled: bool | None = None
    nxm_handler_registered: bool = False
    game_info_enabled: bool = False  # look games up on Steam's store and Wikipedia
    update_check_enabled: bool = True  # ask GitHub at most once a day whether there is a newer version
    guide_fetch_enabled: bool = False  # get approved mod guides from GitHub at most once a day
    copy_saves_here: bool = False  # after each backup on the handheld, copy it to this computer
    look_for_saves_at_start: bool = False  # when the app opens, look for saves that changed since their backup
    custom_mod_targets: list[dict[str, Any]] | None = None
    devices: list[dict[str, Any]] | None = None
    active_device_id: str = ""
    appearance: dict[str, Any] = field(default_factory=dict)  # theme, text size, order of pages: see themes.py

    # Not persisted: why the settings file could not be used, for the UI and CLI to show.
    load_warning: ClassVar[str] = ""
    # Not persisted: True for the copy that Preview Mode works on. save_config() never writes that one.
    practice: ClassVar[bool] = False

    def __post_init__(self) -> None:
        self.hidden_features = _normalize_feature_list(self.hidden_features)
        self.enabled_features = _normalize_feature_list(self.enabled_features)
        self.appearance = clean_appearance(self.appearance)

    def resolved_mode(self) -> str:
        if self.mode in ("local_handheld", "remote_ssh"):
            return self.mode
        return "remote_ssh"

    def get_devices(self) -> list[dict[str, Any]]:
        """Return configured handheld device entries, synthesizing a legacy single-device entry if needed."""
        if self.devices:
            return [dict(d) for d in self.devices if isinstance(d, dict)]
        if self.host.strip() or self.mode == "local_handheld":
            dev_id = self.active_device_id.strip() or _slugify_id(self.host or "local-handheld", "default")
            return [
                {
                    "id": dev_id,
                    "name": self.host.strip() or "This Windows Handheld",
                    "mode": self.resolved_mode(),
                    "host": self.host,
                    "ssh_user": self.ssh_user,
                    "ssh_key": self.ssh_key,
                    "port": int(self.port),
                    "data_root": self.data_root,
                    "mac_address": "",
                }
            ]
        return []

    def upsert_device(
        self,
        device: dict[str, Any] | None = None,
        *,
        device_id: str = "",
        name: str = "",
        mode: str = "",
        host: str = "",
        ssh_user: str = "",
        ssh_key: str | None = None,
        port: int | None = None,
        data_root: str | None = None,
        mac_address: str | None = None,
        activate: bool = True,
    ) -> dict[str, Any]:
        """Insert or update a handheld profile and synchronize top-level connection fields when active."""
        src = dict(device) if isinstance(device, dict) else {}
        eff_mode = str(src.get("mode", mode) or "remote_ssh").strip()
        if eff_mode not in ("remote_ssh", "local_handheld", "auto"):
            raise SafetyViolationError(f"Unsupported connection mode: {eff_mode!r}")

        raw_host = str(src.get("host", host) or "")
        clean_host = sanitize_ssh_field(raw_host, "Handheld host", allow_empty=True)

        existing = self.get_devices()
        if not self.active_device_id and existing:
            self.active_device_id = str(existing[0].get("id") or "")

        eff_name = str(src.get("name", name) or clean_host or "Windows Handheld").strip()
        raw_id = str(src.get("id") or src.get("device_id") or device_id or "").strip()
        candidate_id = _slugify_id(raw_id or eff_name or clean_host, "handheld")
        matched_existing = next((d for d in existing if str(d.get("id") or "") == candidate_id), None)
        if matched_existing is None and not raw_id and eff_mode == "remote_ssh" and clean_host:
            host_matches = [
                d
                for d in existing
                if str(d.get("mode") or "remote_ssh") == "remote_ssh"
                and str(d.get("host") or "").strip().lower() == clean_host.lower()
            ]
            if len(host_matches) == 1:
                matched_existing = host_matches[0]
                candidate_id = str(matched_existing.get("id") or candidate_id)
        eff_id = candidate_id

        user_provided = ("ssh_user" in src and src.get("ssh_user") is not None) or bool(ssh_user)
        if user_provided:
            raw_user = str(src.get("ssh_user", ssh_user) or "")
        elif matched_existing is not None:
            raw_user = str(matched_existing.get("ssh_user") or "")
        else:
            raw_user = ""
        clean_user = sanitize_ssh_field(raw_user, "Handheld username", allow_empty=True, allow_spaces=True)

        key_provided = ("ssh_key" in src and src.get("ssh_key") is not None) or (ssh_key is not None)
        if key_provided:
            raw_key_val = str(
                src["ssh_key"] if ("ssh_key" in src and src.get("ssh_key") is not None) else (ssh_key or "")
            )
            clean_key = sanitize_ssh_key_path(raw_key_val)
        elif matched_existing is not None and str(matched_existing.get("ssh_key") or "").strip():
            clean_key = sanitize_ssh_key_path(str(matched_existing.get("ssh_key") or ""))
        elif eff_mode != "local_handheld":
            inherited_key = sanitize_ssh_key_path(self.ssh_key) if (self.ssh_key or "").strip() else ""
            if not inherited_key:
                default_key_p = Path.home() / ".ssh" / "id_ed25519_ally_companion"
                if default_key_p.is_file():
                    inherited_key = str(default_key_p)
            clean_key = inherited_key
        else:
            clean_key = ""

        port_provided = ("port" in src and src.get("port") is not None) or (port is not None)
        if port_provided:
            raw_port_val = src["port"] if ("port" in src and src.get("port") is not None) else port
        elif matched_existing is not None and matched_existing.get("port") is not None:
            raw_port_val = matched_existing.get("port")
        else:
            raw_port_val = 22
        if isinstance(raw_port_val, bool):
            raise SafetyViolationError("SSH port must be an integer between 1 and 65535.")
        try:
            clean_port = int(raw_port_val if raw_port_val is not None else 22)
        except (TypeError, ValueError) as exc:
            raise SafetyViolationError("SSH port must be an integer between 1 and 65535.") from exc
        if not (1 <= clean_port <= 65535):
            raise SafetyViolationError(f"SSH port must be between 1 and 65535 (got {clean_port}).")

        dr_provided = ("data_root" in src and src.get("data_root") is not None) or (data_root is not None)
        if dr_provided:
            eff_data_root = str(
                src["data_root"] if ("data_root" in src and src.get("data_root") is not None) else (data_root or "")
            ).strip()
        elif matched_existing is not None:
            eff_data_root = str(matched_existing.get("data_root") or "").strip()
        else:
            eff_data_root = ""
        if eff_data_root:
            eff_data_root = assert_safe_windows_target(eff_data_root)

        mac_provided = ("mac_address" in src and src.get("mac_address") is not None) or (mac_address is not None)
        if mac_provided:
            eff_mac = str(
                src["mac_address"]
                if ("mac_address" in src and src.get("mac_address") is not None)
                else (mac_address or "")
            ).strip()
        elif matched_existing is not None:
            eff_mac = str(matched_existing.get("mac_address") or "").strip()
        else:
            eff_mac = ""
        if eff_mac:
            from .features.wake import normalize_mac_address

            eff_mac, _ = normalize_mac_address(eff_mac)

        entry: dict[str, Any] = {
            "id": eff_id,
            "name": eff_name,
            "mode": eff_mode,
            "host": clean_host,
            "ssh_user": clean_user,
            "ssh_key": clean_key,
            "port": clean_port,
            "data_root": eff_data_root,
            "mac_address": eff_mac,
        }

        updated = False
        new_list: list[dict[str, Any]] = []
        for item in existing:
            if str(item.get("id") or "") == eff_id:
                new_list.append(entry)
                updated = True
            else:
                new_list.append(item)
        if not updated:
            new_list.append(entry)
        self.devices = new_list

        if activate or not self.active_device_id or self.active_device_id == eff_id:
            self.select_device(eff_id)
        return dict(entry)

    def select_device(self, device_id: str) -> dict[str, Any]:
        """Select an active handheld by ID and synchronize top-level mode/host/ssh_user/ssh_key/port."""
        target_id = (device_id or "").strip()
        if not target_id:
            raise SafetyViolationError("Device ID cannot be empty.")
        candidates = self.get_devices()
        matched = next((d for d in candidates if str(d.get("id") or "") == target_id), None)
        if matched is None:
            raise SafetyViolationError(f"Unknown device ID: {target_id!r}")

        eff_mode = str(matched.get("mode") or "remote_ssh").strip()
        if eff_mode not in ("remote_ssh", "local_handheld", "auto"):
            raise SafetyViolationError(f"Unsupported connection mode in device entry: {eff_mode!r}")
        clean_host = sanitize_ssh_field(str(matched.get("host") or ""), "Handheld host", allow_empty=True)
        clean_user = sanitize_ssh_field(
            str(matched.get("ssh_user") or ""),
            "Handheld username",
            allow_empty=True,
            allow_spaces=True,
        )
        clean_key = _sanitize_ssh_key_path(str(matched.get("ssh_key") or ""))
        raw_m_port = matched.get("port", 22)
        if isinstance(raw_m_port, bool):
            raise SafetyViolationError("SSH port must be an integer between 1 and 65535.")
        try:
            clean_port = int(raw_m_port if raw_m_port is not None else 22)
        except (TypeError, ValueError) as exc:
            raise SafetyViolationError("SSH port must be an integer between 1 and 65535.") from exc
        if not (1 <= clean_port <= 65535):
            raise SafetyViolationError(f"SSH port must be between 1 and 65535 (got {clean_port}).")
        clean_data_root: str | None = None
        if "data_root" in matched and matched["data_root"] is not None:
            raw_dr = str(matched["data_root"]).strip()
            clean_data_root = assert_safe_windows_target(raw_dr) if raw_dr else ""

        if self.devices is None:
            self.devices = candidates
        self.active_device_id = str(matched["id"])
        self.mode = eff_mode
        self.host = clean_host
        self.ssh_user = clean_user
        self.ssh_key = clean_key
        self.port = clean_port
        if clean_data_root is not None:
            self.data_root = clean_data_root
        sanitized_match = dict(matched)
        sanitized_match.update({
            "mode": eff_mode,
            "host": clean_host,
            "ssh_user": clean_user,
            "ssh_key": clean_key,
            "port": clean_port,
        })
        if clean_data_root is not None:
            sanitized_match["data_root"] = clean_data_root
        return sanitized_match

    def add_custom_mod_target(
        self,
        name: str,
        install_dir: str,
        *,
        adapter: str = "generic",
    ) -> dict[str, Any]:
        """Register a custom moddable game directory after checking path safety."""
        clean_name = (name or "").strip()
        clean_dir = (install_dir or "").strip()
        if not clean_name or not clean_dir:
            raise SafetyViolationError("Enter the game's name and its folder on the handheld.")
        clean_dir = assert_safe_windows_target(clean_dir)

        raw_adapter = (adapter or "generic").strip().lower() or "generic"
        if not re.fullmatch(r"[a-z0-9_.-]{1,48}", raw_adapter):
            raise SafetyViolationError(f"Unsupported mod adapter: {adapter!r}")
        clean_adapter = _ADAPTER_ALIASES.get(raw_adapter, raw_adapter)

        target_id = f"custom:{_slugify_id(clean_name, 'game')}"
        entry = {
            "id": target_id,
            "name": clean_name,
            "install_dir": clean_dir,
            "adapter": clean_adapter,
        }
        cur = [dict(t) for t in (self.custom_mod_targets or []) if isinstance(t, dict)]
        cur = [t for t in cur if str(t.get("id") or "") != target_id]
        cur.append(entry)
        self.custom_mod_targets = cur
        return dict(entry)

    def remove_custom_mod_target(self, target_id_or_name: str) -> bool:
        """Remove a custom mod target by ID or case-insensitive display name."""
        needle = (target_id_or_name or "").strip().lower()
        if not needle or not self.custom_mod_targets:
            return False
        kept = [
            dict(t)
            for t in self.custom_mod_targets
            if isinstance(t, dict)
            and str(t.get("id") or "").lower() != needle
            and str(t.get("name") or "").lower() != needle
        ]
        removed = len(kept) != len(self.custom_mod_targets)
        self.custom_mod_targets = kept
        return removed


def config_dir() -> Path:
    custom = os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip()
    if custom:
        return Path(custom).expanduser()
    return Path.home() / ".ally-companion"


def config_path() -> Path:
    return config_dir() / "config.json"


def _sanitize_persisted_device_entry(raw_dev: Any) -> dict[str, Any] | None:
    if not isinstance(raw_dev, dict):
        return None
    raw_mode = raw_dev.get("mode", "remote_ssh")
    eff_mode = str(raw_mode).strip() if isinstance(raw_mode, str) else "remote_ssh"
    if eff_mode not in ("remote_ssh", "local_handheld", "auto"):
        eff_mode = "remote_ssh"

    def _safe_str(val: Any) -> str:
        return str(val) if isinstance(val, (str, int, float)) and not isinstance(val, bool) else ""

    try:
        clean_host = sanitize_ssh_field(_safe_str(raw_dev.get("host", "")), "Handheld host", allow_empty=True)
    except SafetyViolationError:
        clean_host = ""
    try:
        clean_user = sanitize_ssh_field(
            _safe_str(raw_dev.get("ssh_user", "")),
            "Handheld username",
            allow_empty=True,
            allow_spaces=True,
        )
    except SafetyViolationError:
        clean_user = ""
    try:
        clean_key = _sanitize_ssh_key_path(_safe_str(raw_dev.get("ssh_key", "")))
    except SafetyViolationError:
        clean_key = ""

    raw_p = raw_dev.get("port", 22)
    try:
        parsed_p = int(raw_p) if (raw_p is not None and not isinstance(raw_p, bool)) else 22
    except (TypeError, ValueError):
        parsed_p = 22
    clean_port = parsed_p if 1 <= parsed_p <= 65535 else 22

    raw_dr = _safe_str(raw_dev.get("data_root", "")).strip()
    if raw_dr:
        try:
            clean_dr = assert_safe_windows_target(raw_dr)
        except SafetyViolationError:
            clean_dr = ""
    else:
        clean_dr = ""

    raw_mac = _safe_str(raw_dev.get("mac_address", "")).strip()
    if raw_mac:
        from .features.wake import normalize_mac_address

        try:
            clean_mac, _ = normalize_mac_address(raw_mac)
        except SafetyViolationError:
            clean_mac = ""
    else:
        clean_mac = ""

    raw_name = _safe_str(raw_dev.get("name", "")).strip()
    raw_id = _safe_str(raw_dev.get("id", "")).strip()
    if not raw_id and not raw_name and not clean_host and eff_mode != "local_handheld":
        return None
    eff_name = raw_name or clean_host or ("This Windows Handheld" if eff_mode == "local_handheld" else "Windows Handheld")
    eff_id = _slugify_id(raw_id or eff_name or clean_host, "handheld")
    return {
        "id": eff_id,
        "name": eff_name,
        "mode": eff_mode,
        "host": clean_host,
        "ssh_user": clean_user,
        "ssh_key": clean_key,
        "port": clean_port,
        "data_root": clean_dr,
        "mac_address": clean_mac,
    }


def _sanitize_persisted_custom_mod_target(raw_item: Any) -> dict[str, Any] | None:
    if not isinstance(raw_item, dict):
        return None
    raw_name = raw_item.get("name", "")
    raw_dir = raw_item.get("install_dir", "")
    if not isinstance(raw_name, str) or not isinstance(raw_dir, str):
        return None
    clean_name = raw_name.strip()
    clean_dir_raw = raw_dir.strip()
    if not clean_name or not clean_dir_raw:
        return None
    try:
        clean_dir = assert_safe_windows_target(clean_dir_raw)
    except SafetyViolationError:
        return None
    raw_adapter = str(raw_item.get("adapter") or "generic").strip().lower() or "generic"
    if not re.fullmatch(r"[a-z0-9_.-]{1,48}", raw_adapter):
        raw_adapter = "generic"
    clean_adapter = _ADAPTER_ALIASES.get(raw_adapter, raw_adapter)
    raw_id = str(raw_item.get("id") or "").strip()
    target_id = raw_id if raw_id.startswith("custom:") else f"custom:{_slugify_id(clean_name, 'game')}"
    return {
        "id": target_id,
        "name": clean_name,
        "install_dir": clean_dir,
        "adapter": clean_adapter,
    }


CONFIG_LOCK_TIMEOUT_SECONDS = 10.0
_CONFIG_THREAD_LOCK = threading.RLock()
_config_lock_depth: dict[str, int] = {}

# These describe one connection and only make sense together, so a merge never mixes them field by field.
_DEVICE_GROUP_FIELDS = frozenset({
    "mode",
    "host",
    "ssh_user",
    "ssh_key",
    "port",
    "data_root",
    "devices",
    "active_device_id",
})


def _try_lock_fd(fh: Any) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock_fd(fh: Any) -> None:
    with contextlib.suppress(OSError):
        if os.name == "nt":
            import msvcrt

            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


@contextlib.contextmanager
def config_write_lock(
    directory: Path | None = None,
    *,
    timeout: float = CONFIG_LOCK_TIMEOUT_SECONDS,
) -> Iterator[None]:
    """Serialize settings writes across threads and companion processes; re-entrant within one thread.

    The operating system drops the lock if its holder crashes. Never hold it during network calls.
    """
    base = Path(directory) if directory is not None else config_dir()
    key = os.path.abspath(base)
    if not _CONFIG_THREAD_LOCK.acquire(timeout=max(0.0, timeout)):
        raise SafetyViolationError("Settings are being saved by another task. Try again in a moment.")
    try:
        if _config_lock_depth.get(key, 0) > 0:
            _config_lock_depth[key] += 1
            try:
                yield
            finally:
                _config_lock_depth[key] -= 1
            return
        base.mkdir(parents=True, exist_ok=True)
        with open(base / "config.lock", "a+b") as fh:
            deadline = time.monotonic() + max(0.0, timeout)
            while not _try_lock_fd(fh):
                if time.monotonic() >= deadline:
                    raise SafetyViolationError(
                        "Settings are being saved by another Ally Companion process. Try again in a moment."
                    )
                time.sleep(0.05)
            _config_lock_depth[key] = 1
            try:
                yield
            finally:
                _config_lock_depth.pop(key, None)
                _unlock_fd(fh)
    finally:
        _CONFIG_THREAD_LOCK.release()


def _read_raw_config(path: Path) -> tuple[dict[str, Any] | None, str]:
    """Return ``(settings, problem)`` where problem is ``""``, ``"missing"``, ``"corrupt"``, or ``"unreadable"``."""
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return None, "missing"
    except OSError:
        return None, "unreadable"
    try:
        parsed = json.loads(data.decode("utf-8-sig"))
    except ValueError:  # covers JSONDecodeError and UnicodeDecodeError
        return None, "corrupt"
    return (parsed, "") if isinstance(parsed, dict) else (None, "corrupt")


def _quarantine_config(path: Path) -> Path | None:
    """Move a damaged settings file aside so nothing can overwrite it. Returns None if it could not be moved."""
    stamp = time.strftime("%Y%m%d_%H%M%S")
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    idx = 1
    while target.exists():
        target = path.with_name(f"{path.name}.corrupt-{stamp}_{idx}")
        idx += 1
    try:
        os.replace(path, target)
    except OSError:
        return None
    return target


def _defaults_with_warning(message: str) -> CompanionConfig:
    cfg = CompanionConfig()
    cfg.load_warning = message  # type: ignore[misc]
    print(f"Warning: {message}", file=sys.stderr)
    return cfg


def _remember_baseline(cfg: CompanionConfig, path: Path, stored: dict[str, Any]) -> None:
    """Record what this object last saw on disk, so a later save writes only what its owner changed."""
    cfg._baseline = (os.path.abspath(path), copy.deepcopy(stored))  # type: ignore[attr-defined]


def load_config(path: Path | None = None) -> CompanionConfig:
    """Load settings. A damaged file is moved aside and reported, never silently replaced by defaults."""
    eff_path = Path(path) if path is not None else config_path()
    if not eff_path.is_file():
        return CompanionConfig()
    raw, problem = _read_raw_config(eff_path)
    if problem == "missing":
        return CompanionConfig()
    if problem == "corrupt":
        kept = _quarantine_config(eff_path)
        return _defaults_with_warning(
            f"The settings file was damaged and has been kept as {kept.name}. Default settings are in use."
            if kept is not None
            else f"The settings file {eff_path} is damaged and could not be moved aside. Changes will not be saved."
        )
    if raw is None:
        cfg = _defaults_with_warning(
            f"The settings file {eff_path} could not be read. Default settings are in use and changes will not be "
            "saved. Restart Ally Companion."
        )
        # The file may become readable again, so remember that these defaults must not replace it.
        cfg._blocked_path = os.path.abspath(eff_path)  # type: ignore[attr-defined]
        return cfg

    defaults = CompanionConfig()
    coerced: dict[str, Any] = {}
    str_fields = (
        "mode",
        "host",
        "ssh_user",
        "ssh_key",
        "data_root",
        "nexus_api_key",
        "xbox_remote_play_client",
        "pc_streaming_host",
        "custom_emulation_root",
        "active_device_id",
    )
    for sf in str_fields:
        if sf in raw:
            val = raw[sf]
            coerced[sf] = (
                str(val)
                if isinstance(val, (str, int, float)) and not isinstance(val, bool)
                else getattr(defaults, sf)
            )

    if "mode" in coerced:
        eff_top_mode = coerced["mode"].strip()
        coerced["mode"] = eff_top_mode if eff_top_mode in ("remote_ssh", "local_handheld", "auto") else "remote_ssh"
    if "host" in coerced:
        try:
            coerced["host"] = sanitize_ssh_field(coerced["host"], "Handheld host", allow_empty=True)
        except SafetyViolationError:
            coerced["host"] = ""
    if "ssh_user" in coerced:
        try:
            coerced["ssh_user"] = sanitize_ssh_field(
                coerced["ssh_user"],
                "Handheld username",
                allow_empty=True,
                allow_spaces=True,
            )
        except SafetyViolationError:
            coerced["ssh_user"] = ""
    if "ssh_key" in coerced:
        try:
            coerced["ssh_key"] = sanitize_ssh_key_path(coerced["ssh_key"])
        except SafetyViolationError:
            coerced["ssh_key"] = ""
    if "data_root" in coerced:
        raw_top_dr = coerced["data_root"].strip()
        if raw_top_dr:
            try:
                coerced["data_root"] = assert_safe_windows_target(raw_top_dr)
            except SafetyViolationError:
                coerced["data_root"] = ""
        else:
            coerced["data_root"] = ""
    if "xbox_remote_play_client" in coerced:
        x_val = coerced["xbox_remote_play_client"].strip()
        coerced["xbox_remote_play_client"] = (
            x_val if x_val in ("xbox_app", "better_xcloud", "greenlight") else "xbox_app"
        )
    if "pc_streaming_host" in coerced:
        try:
            coerced["pc_streaming_host"] = sanitize_ssh_field(
                coerced["pc_streaming_host"],
                "PC streaming host",
                allow_empty=True,
            )
        except SafetyViolationError:
            coerced["pc_streaming_host"] = ""
    if "custom_emulation_root" in coerced:
        raw_emu_r = coerced["custom_emulation_root"].strip()
        if raw_emu_r:
            try:
                coerced["custom_emulation_root"] = assert_safe_windows_target(raw_emu_r)
            except SafetyViolationError:
                coerced["custom_emulation_root"] = ""
        else:
            coerced["custom_emulation_root"] = ""
    if "hidden_features" in raw:
        coerced["hidden_features"] = _normalize_feature_list(raw["hidden_features"])
    if "enabled_features" in raw:
        coerced["enabled_features"] = _normalize_feature_list(raw["enabled_features"])
    if "mobile_enabled" in raw:
        coerced["mobile_enabled"] = raw["mobile_enabled"] if isinstance(raw["mobile_enabled"], bool) else None
    if "nxm_handler_registered" in raw:
        coerced["nxm_handler_registered"] = (
            bool(raw["nxm_handler_registered"]) if isinstance(raw["nxm_handler_registered"], bool) else False
        )
    if "game_info_enabled" in raw:
        coerced["game_info_enabled"] = raw["game_info_enabled"] is True
    if "update_check_enabled" in raw:
        coerced["update_check_enabled"] = raw["update_check_enabled"] is not False
    if "guide_fetch_enabled" in raw:
        coerced["guide_fetch_enabled"] = raw["guide_fetch_enabled"] is True
    if "copy_saves_here" in raw:
        coerced["copy_saves_here"] = raw["copy_saves_here"] is True
    if "look_for_saves_at_start" in raw:
        coerced["look_for_saves_at_start"] = raw["look_for_saves_at_start"] is True
    if "appearance" in raw:
        coerced["appearance"] = raw["appearance"]
    if "nexus_api_key" in coerced and any(ord(c) < 32 for c in coerced["nexus_api_key"]):
        coerced["nexus_api_key"] = ""

    if "port" in raw:
        raw_port = raw["port"]
        try:
            parsed_port = int(raw_port) if not isinstance(raw_port, bool) else 22
        except (TypeError, ValueError):
            parsed_port = 22
        coerced["port"] = parsed_port if 1 <= parsed_port <= 65535 else 22

    if "excluded_games" in raw:
        raw_ex = raw["excluded_games"]
        coerced["excluded_games"] = (
            [str(x) for x in raw_ex if isinstance(x, str) and x.strip()]
            if isinstance(raw_ex, list)
            else None
        )
    if "custom_mod_targets" in raw:
        raw_ct = raw["custom_mod_targets"]
        if isinstance(raw_ct, list):
            sanitized_targets: list[dict[str, Any]] = []
            seen_target_ids: set[str] = set()
            for item in raw_ct:
                s_target = _sanitize_persisted_custom_mod_target(item)
                if s_target is not None and s_target["id"] not in seen_target_ids:
                    seen_target_ids.add(s_target["id"])
                    sanitized_targets.append(s_target)
            coerced["custom_mod_targets"] = sanitized_targets
        else:
            coerced["custom_mod_targets"] = None
    if "devices" in raw:
        raw_devs = raw["devices"]
        if isinstance(raw_devs, list):
            sanitized_devs: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            for item in raw_devs:
                s_dev = _sanitize_persisted_device_entry(item)
                if s_dev is not None and s_dev["id"] not in seen_ids:
                    seen_ids.add(s_dev["id"])
                    sanitized_devs.append(s_dev)
            coerced["devices"] = sanitized_devs
        else:
            coerced["devices"] = None

    cfg = CompanionConfig(**coerced)
    if cfg.devices:
        act_id = cfg.active_device_id.strip()
        active_dev = next((d for d in cfg.devices if str(d.get("id") or "") == act_id), cfg.devices[0])
        cfg.active_device_id = str(active_dev["id"])
        cfg.mode = str(active_dev["mode"])
        cfg.host = str(active_dev["host"])
        cfg.ssh_user = str(active_dev["ssh_user"])
        cfg.ssh_key = str(active_dev["ssh_key"])
        cfg.port = int(active_dev["port"])
        cfg.data_root = str(active_dev.get("data_root") or "")
    _remember_baseline(cfg, eff_path, asdict(cfg))
    return cfg


def _merge_devices(base: Any, mine: Any, disk: Any) -> list[dict[str, Any]] | None:
    """Three-way merge of paired devices by ID: keep this owner's edits, adopt other writers' adds and removals."""
    if not isinstance(disk, list):
        return mine if mine != base else disk
    base_by = {str(d.get("id") or ""): d for d in (base or [])}
    mine_by = {str(d.get("id") or ""): d for d in (mine or [])}
    disk_by = {str(d.get("id") or ""): d for d in disk}
    out: list[dict[str, Any]] = []
    for dev_id, dev in mine_by.items():
        if dev != base_by.get(dev_id):
            out.append(dev)
        elif dev_id in disk_by:
            out.append(disk_by[dev_id])
    out.extend(d for dev_id, d in disk_by.items() if dev_id not in mine_by and dev_id not in base_by)
    return out


def _merge_with_disk(cfg: CompanionConfig, target: Path) -> None:
    """Adopt settings another writer stored since ``cfg`` was loaded, except those this owner changed."""
    baseline = getattr(cfg, "_baseline", None)
    if baseline is None or baseline[0] != os.path.abspath(target) or not target.is_file():
        return
    base = baseline[1]
    disk = asdict(load_config(target))
    mine = asdict(cfg)
    if disk == base:
        return
    for key, disk_val in disk.items():
        if key not in _DEVICE_GROUP_FIELDS and mine[key] == base.get(key):
            setattr(cfg, key, disk_val)
    if all(mine[key] == base.get(key) for key in _DEVICE_GROUP_FIELDS):
        for key in _DEVICE_GROUP_FIELDS:
            setattr(cfg, key, disk[key])
    else:
        cfg.devices = _merge_devices(base.get("devices"), mine["devices"], disk["devices"])


def save_config(cfg: CompanionConfig, path: Path | None = None) -> Path:
    """Save settings under the cross-process lock.

    A config from ``load_config`` (or one saved before) first adopts what other writers stored in the meantime.
    A freshly constructed config replaces the file. An unreadable or damaged file is never overwritten.
    Settings that this version does not know stay as they are: a newer version may have written them.
    """
    target = Path(path) if path is not None else (config_dir() / "config.json")
    if cfg.practice:
        return target
    with config_write_lock(target.parent):
        on_disk: dict[str, Any] | None = None
        if target.exists():
            on_disk, problem = _read_raw_config(target)
            blocked = getattr(cfg, "_blocked_path", "") == os.path.abspath(target)
            if blocked or problem == "unreadable" or (problem == "corrupt" and _quarantine_config(target) is None):
                raise SafetyViolationError(
                    f"Settings were not saved: the existing file {target} could not be read, "
                    "so it was left untouched."
                )
            _merge_with_disk(cfg, target)
        stored = asdict(cfg)
        unknown = {key: value for key, value in (on_disk or {}).items() if key not in stored}
        written = write_json_atomic(target, {**stored, **unknown}, mode=0o600)
        _remember_baseline(cfg, target, stored)
    return written
