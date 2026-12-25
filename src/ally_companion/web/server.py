"""Zero-dependency localhost Web Console server with CSPRNG token auth, CSP, and streamed transfers."""

from __future__ import annotations

import argparse
import contextlib
import copy
import hashlib
import http.client
import json
import os
import queue
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PureWindowsPath
from typing import Any

from .. import __version__, own_program, updates
from ..config import (
    CompanionConfig,
    config_dir,
    config_write_lock,
    load_config,
    sanitize_ssh_key_path,
    save_config,
)
from ..connect import Finder, HandheldSide, ask_who, connected_networks
from ..discovery.handheld_profiles import classify_handheld_profile
from ..features.battery import get_battery_and_sleep_diagnostics
from ..features.capabilities import (
    NeedsHandheldError,
    inspect_capabilities,
    run_capability_setup_action,
)
from ..features.cleaner import preview_or_clean_orphaned_caches
from ..features.cleanup import game_facts, read_steam_times
from ..features.computers import list_computers, remove_computer
from ..features.controller import (
    backup_controller_profiles,
    inspect_controller_profiles,
    list_controller_profile_backups,
    restore_controller_profiles,
)
from ..features.covers import game_covers, rom_covers
from ..features.emudeck import audit_emudeck, backup_emudeck_saves
from ..features.game_info import forget_game_info, look_up_game
from ..features.media import (
    EVERY_CAPTURE,
    FULL_IMAGE_MAX_BYTES,
    export_media_to_local,
    list_handheld_media,
    read_media_previews,
    read_media_thumbnail_bytes,
    validate_media_export_dir,
)
from ..features.mods import (
    apply_mod_profile,
    check_game_update_mod_guard,
    discover_moddable_games,
    install_mod_via_transport,
    list_installed_mods,
    list_mod_backups,
    list_mod_profiles,
    own_guides,
    rollback_mod_backup_via_transport,
    save_mod_profile,
    set_steam_update_on_launch_guard,
    toggle_or_remove_mod_via_transport,
)
from ..features.mods.archive import (
    inspect_mod_archive,
    parse_fomod_xml,
    read_fomod_xml_from_archive,
)
from ..features.mods.discovery import normalize_mod_adapter
from ..features.mods.engines import missing_mod_note
from ..features.mods.game_rules import describe, loader_files, rules_for
from ..features.mods.guide_files import GuideError
from ..features.mods.nexus_links import download_link, remove_link, waiting_links
from ..features.mods.placed import choose_place, place_mod
from ..features.mods.search import search_mods, update_check_message
from ..features.mods.sources import curated_loaders, fetch_nexus_mod_info, search_smapi_mods
from ..features.mods.thunderstore import check_can_add, download_package, mods_to_add
from ..features.playnite_import import MAX_FILE_BYTES
from ..features.playtime_store import read_playtime
from ..features.presets import PRESET_DEFINITIONS, apply_preset
from ..features.rescue import (
    close_hung_application,
    is_protected_process,
    list_closable_games_and_launchers,
)
from ..features.roms import MAX_ROM_BYTES, add_rom, check_file_type, list_rom_library
from ..features.save_picker import back_up_chosen, find_saves, for_display, load_scan, store_scan
from ..features.saves import (
    check_cloud_save_sync_health,
    delete_save_snapshot,
    list_save_snapshots,
    only_backup_of,
    preview_or_restore_save_snapshot,
    run_save_backup,
)
from ..features.sd_formatter import preview_or_migrate_sd_to_ntfs, preview_or_resume_sd_restore
from ..features.snapshot import collect_overview_snapshot
from ..features.startup import (
    is_protected_startup_entry,
    list_user_startup_apps,
    restore_user_startup_defaults,
    set_user_startup_app_enabled,
)
from ..features.storage import (
    ARCHIVE_STEPS,
    MOVE_STEPS,
    RESTORE_ARCHIVE_STEPS,
    list_installed_games,
    preview_or_archive_steam_game,
    preview_or_move_steam_game,
    preview_or_restore_archived_game,
    request_graceful_steam_shutdown,
    run_steam_move_with_progress,
)
from ..features.streaming import inspect_streaming_and_emulation, launch_streaming_app
from ..features.transfers import (
    list_remote_directory,
    list_transfer_roots,
    pull_file_from_handheld,
    send_file_to_handheld,
)
from ..features.travel import run_travel_readiness_check
from ..features.wake import send_wake_on_lan
from ..guides import get_help_reference, get_mod_guides
from ..jobs import JobCancelledError, JobManager, ProgressReporter
from ..locks import LockLease, OperationLockedError, OperationLockManager, plain_operation_name
from ..pairing_wizard import (
    PAIR_APPROVAL_SECONDS,
    PairingConnectionError,
    PendingPinPairing,
    build_handheld_bootstrap_bundle,
    ensure_companion_ssh_key,
    export_sanitized_config,
    finish_pin_pairing,
    import_config_json,
    mask_secret_key,
    run_local_preflight,
)
from ..problem_report import build_problem_report, form_answers
from ..provisioning import deploy_local_app_to_handheld, inspect_handheld_local_app_status
from ..safety import (
    SafetyViolationError,
    assert_safe_drive_letter,
    assert_safe_windows_target,
    bind_exclusive_http_server,
    pairing_part_missing,
    plain_error,
    sanitize_ssh_field,
    send_http_json_response,
    sha256_file,
    validate_single_folder_name,
)
from ..sync import (
    capture_shared_settings,
    copies_on_this_computer,
    delete_copy_on_this_computer,
    diff_shared_settings,
    load_cached_handheld_snapshot,
    record_local_mutation,
    run_full_companion_sync,
    save_cached_handheld_snapshot,
    sync_bidirectional_state,
    sync_save_snapshots,
)
from ..themes import backgrounds, clean_appearance, describe_appearance
from ..transport import HandheldTransport, LocalWindowsTransport, SshTransport
from ..update_helper import (
    confirm_started,
    note_open_window,
    note_starting,
    refuse_when_open_twice,
    start_helper,
)
from .auto_backups import AutoBackups
from .demo_data import (
    demo_battery,
    demo_capture_png,
    demo_captures,
    demo_computers,
    demo_covers,
    demo_earlier_versions,
    demo_mod_backups,
    demo_mod_dir,
    demo_mod_profiles,
    demo_preset_summary,
    demo_processes,
    demo_rom_covers,
    demo_rom_library,
    demo_save_scan,
    demo_steam_times,
    demo_travel,
    demo_update_status,
    new_demo_backups,
    new_demo_leftovers,
    new_demo_mods,
    new_demo_nexus_links,
    new_demo_old_backups,
    new_demo_roms,
)
from .native_window import end_program_soon, launch_native_or_app_window, show_running_app
from .playnite import PlayniteImport
from .playtime import Playtime
from .ui import app_icon, render_console_html

CSP_HEADER_VALUE = (
    "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
    "script-src 'none'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)
POWER_ACTIONS = ("hibernate", "sleep", "restart")
POWER_OFFLINE_WAIT_SECONDS = 30.0
POWER_POLL_INTERVAL_SECONDS = 2.0
POWER_FAILURE_SETTLE_SECONDS = 6.0
# What a task may raise when the handheld or a website stops answering, or when it refuses. Anything else is a bug.
_PLAIN_ERRORS = (ValueError, OSError, RuntimeError, subprocess.SubprocessError, http.client.HTTPException)
STILL_AWAKE_MESSAGE = "The handheld is still awake. Do not put it in a bag or case."
# Shown for a moment before the app's page. It has the same background, and the link appears only if it stays.
_LAUNCH_PAGE = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
    '<meta name="color-scheme" content="light dark">'
    '<meta http-equiv="refresh" content="0;url=/"><title>Ally Companion</title><link rel="icon" type="image/png" href="{icon}"><style>'
    "html {{ background: {light}; }} @media (prefers-color-scheme: dark) {{ html {{ background: {dark}; }} }}"
    " a {{ color: #808080; font: 16px system-ui, sans-serif; animation: late 0s 2s both; }} @keyframes late {{ from {{ opacity: 0; }} }}"
    '</style></head><body><p><a href="/">Open Ally Companion</a></p></body></html>'
)
_LOCKED_PAGE = (
    '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Ally Companion</title></head>'
    "<body><h1>This window is not signed in</h1><p>Start Ally Companion again from its app or launcher, or open "
    "the one-time link shown in the terminal where it is running.</p></body></html>"
)
DEFAULT_MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB streamed transfer ceiling
DEFAULT_MOD_ARCHIVE_MAX_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB mod archive ceiling
DEFAULT_STREAM_CHUNK_BYTES = 262_144  # 256 KiB streaming buffer


def _in_background(work: Callable[[], Any]) -> Callable[[], Any]:
    """Start the work now. Calling the answer waits for it, and raises what the work raised."""
    done: Future[Any] = Future()

    def run() -> None:
        try:
            done.set_result(work())
        except BaseException as exc:  # noqa: BLE001 - whoever waits gets it
            done.set_exception(exc)

    threading.Thread(target=run, name="ally-read-ahead", daemon=True).start()
    return done.result


def run_sd_resume(
    reporter: ProgressReporter,
    transport: HandheldTransport,
    letter: str,
    *,
    staging_path: str,
    keep_staging_backup: bool,
) -> dict[str, Any]:
    """Finish an interrupted card restore as a job. Never formats."""
    reporter.update(pct=2, stage="stage3_restore", message=f"Looking for the backup of {letter}:")
    res = preview_or_resume_sd_restore(
        transport,
        drive_letter=letter,
        staging_path=staging_path,
        dry_run=False,
        keep_staging_backup=keep_staging_backup,
        progress=reporter,
    )
    if not res.get("ok", True):
        raise SafetyViolationError(str(res.get("error") or f"Could not finish restoring {letter}:."))
    kept = f" The backup is still at {res['staging_path']}." if res.get("staging_preserved") else ""
    count = int(res.get("files") or 0)
    reporter.update(message=f"{'1 file' if count == 1 else f'{count:,} files'} put back on {letter}: and checked.{kept}")
    return res


def _answers(body: dict[str, Any]) -> dict[str, Any] | None:
    """Return the answers to a mod's own questions."""
    answers = body.get("fomod_selections")
    return answers if isinstance(answers, dict) else None


def _media_export_dest(body: dict[str, Any]) -> Path:
    raw_dest = str(body.get("dest_dir") or "").strip()
    if "\x00" in raw_dest:
        raise SafetyViolationError("dest_dir must be a valid folder path.")
    return validate_media_export_dir(raw_dest or Path.home() / "Pictures" / "Ally Companion Captures")


def content_disposition(filename: str) -> str:
    """Build an attachment header for any filename: an ASCII fallback plus the RFC 5987 UTF-8 form."""
    name = "".join(c for c in filename if ord(c) >= 32 and ord(c) != 127) or "download.bin"
    ascii_name = "".join(c if c.isascii() and c not in '"\\' else "_" for c in name)
    encoded = urllib.parse.quote(name.encode("utf-8", errors="replace"), safe="")
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{encoded}"


def update_shared_config(
    config_lock: Any,
    get_config: Callable[[], CompanionConfig],
    work: Callable[[CompanionConfig], Any],
) -> Any:
    """Run ``work`` on a private copy of the settings, then merge its changes back.

    ``work`` may contact the handheld, so the lock is held only for the copy and the merge. A setting someone
    else changed meanwhile keeps their value.
    """
    with config_lock:
        source = get_config()
        working = copy.deepcopy(source)
    before = copy.deepcopy(working)
    try:
        return work(working)
    finally:
        # save_config() compares against the last saved values, so carry those over with each merged setting.
        saved = getattr(working, "_baseline", None)
        with config_lock:
            live = get_config()
            if live.practice != source.practice:
                live = source  # Preview Mode was turned on or off meanwhile. Its changes never reach the real settings.
            live_saved = getattr(live, "_baseline", None)
            if saved is not None and live_saved is None:
                live._baseline = copy.deepcopy(saved)  # type: ignore[attr-defined]
            for item in fields(live):
                old, new = getattr(before, item.name), getattr(working, item.name)
                if new != old and getattr(live, item.name) == old:
                    setattr(live, item.name, copy.deepcopy(new))
                    if saved is not None and live_saved is not None and saved[0] == live_saved[0]:
                        live_saved[1][item.name] = copy.deepcopy(saved[1].get(item.name))


def _not_copied(saves: dict[str, Any]) -> str:
    """Say what a copy of the save backups left out, or return an empty string."""
    different = [str(c.get("name") or "") for c in saves.get("conflicts") or []]
    said = [str(w) for w in saves.get("warnings") or []]
    if different:
        said.append(f"Not copied, because the other place has a different version with the same name: {', '.join(different[:5])}.")
    return " ".join(said)


@contextlib.contextmanager
def edit_config(config_lock: Any, get_config: Callable[[], CompanionConfig]) -> Iterator[CompanionConfig]:
    """Change settings in several steps that no other thread or companion process can interleave with.

    ``config_lock`` is always taken before the cross-process lock. Never contact the handheld inside.
    """
    with config_lock, config_write_lock():
        cfg = get_config()
        if (config_dir() / "config.json").is_file():
            save_config(cfg)  # Adopts what another process stored, so a list edit below starts from it.
        yield cfg


def _power_command(action: str) -> str:
    if action == "hibernate":
        return "shutdown.exe /h; exit $LASTEXITCODE"
    if action == "sleep":
        return (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "if (-not [System.Windows.Forms.Application]::SetSuspendState("
            "[System.Windows.Forms.PowerState]::Suspend, $false, $false)) "
            "{ [Console]::Error.WriteLine('Windows refused to sleep.'); exit 1 }"
        )
    if action == "restart":
        return 'shutdown.exe /r /t 2 /c "Ally Companion restart requested"; exit $LASTEXITCODE'
    raise ValueError(f"Unsupported power action: {action}")


def check_power_action_allowed(transport: HandheldTransport, action: str) -> None:
    """Refuse a power action while any companion host is working on the handheld or if it cannot hibernate."""
    from ..device_lock import assert_device_idle

    assert_device_idle(transport)
    if action != "hibernate":
        return
    from ..features.battery import query_hibernate_available

    available = query_hibernate_available(transport)
    if available is not True:
        reason = (
            "Hibernate is turned off or not supported on this handheld."
            if available is False
            else "Ally Companion could not confirm that this handheld can hibernate."
        )
        raise SafetyViolationError(
            f"{reason} Nothing was sent. {STILL_AWAKE_MESSAGE} Shut it down from the Start menu instead."
        )


def run_power_action(
    reporter: ProgressReporter,
    transport: HandheldTransport | None,
    action: str,
    *,
    delay_seconds: float,
    local_device: bool = False,
    hook: Callable[[str, HandheldTransport | None], None] | None = None,
) -> dict[str, Any]:
    """Dispatch a power action as a job and report whether the handheld really went offline.

    The job holds the operation lock from submission until this returns, so nothing can start in between.
    """
    reporter.update(pct=10, stage="waiting", message=f"Sending {action} to the handheld.")
    time.sleep(max(0.0, delay_seconds))
    reporter.raise_if_cancelled()
    if transport is None and hook is None:
        message = f"Simulated {action} in Preview Mode."
        reporter.update(message=message)
        return {"ok": True, "action": action, "outcome": "simulated", "message": message}
    if transport is not None:
        check_power_action_allowed(transport, action)

    reporter.update(pct=40, stage="dispatching")
    error = ""
    dispatched_at = time.monotonic()
    if hook is not None:
        hook(action, transport)
    elif transport is not None:
        try:
            res = transport.run_powershell(_power_command(action), timeout=15)
            if not res.ok:
                error = (res.stderr or res.stdout or f"exit code {res.returncode}").strip()
        except (OSError, subprocess.SubprocessError) as exc:
            error = str(exc) or exc.__class__.__name__

    if hook is not None or local_device or transport is None:
        # Nothing here can watch the device it is running on go to sleep.
        if error:
            raise SafetyViolationError(f"{STILL_AWAKE_MESSAGE} Windows did not {action}: {error}")
        message = f"Windows accepted the {action} request. Check that the screen is off before bagging the handheld."
        reporter.update(message=message)
        return {"ok": True, "action": action, "outcome": "unconfirmed", "message": message}

    reporter.update(pct=60, stage="verifying", message="Checking that the handheld went offline.")
    deadline = time.monotonic() + POWER_OFFLINE_WAIT_SECONDS
    misses = 0
    while True:
        if transport.probe().get("ok"):
            misses = 0
            # The connection often drops mid-command, so an error only counts once the handheld still answers.
            if error and time.monotonic() - dispatched_at >= POWER_FAILURE_SETTLE_SECONDS:
                raise SafetyViolationError(f"{STILL_AWAKE_MESSAGE} Windows did not {action}: {error}")
        else:
            misses += 1
            if misses >= 2:
                message = (
                    "The handheld is restarting."
                    if action == "restart"
                    else f"The handheld went offline after the {action} request. "
                    "Check that its screen and fan are off before putting it in a bag."
                )
                reporter.update(message=message)
                return {"ok": True, "action": action, "outcome": "offline", "message": message}
        if time.monotonic() >= deadline and misses == 0:
            detail = f" ({error})" if error else ""
            raise SafetyViolationError(f"{STILL_AWAKE_MESSAGE} It is still answering after the {action} request{detail}.")
        time.sleep(POWER_POLL_INTERVAL_SECONDS)


class _WebPinPairing:
    """One PIN pairing shown in the console: nothing is saved until the user confirms the codes match."""

    def __init__(self, pending: PendingPinPairing) -> None:
        self.pairing_id = secrets.token_hex(12)
        self.pending = pending
        self.confirmed = False
        self.guard = threading.Lock()
        self.done: dict[str, Any] | None = None  # the handheld says it only for a moment, and the user may confirm later
        self.outcome: dict[str, Any] | None = None


@dataclass
class ConsoleState:
    token: str
    port: int
    config: CompanionConfig
    demo_mode: bool = False
    open_setup_wizard: bool = False
    cache_ttl_seconds: float = 10.0
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES
    ssh_dir: Path | None = None
    transport_override: HandheldTransport | None = None
    shutdown_event: threading.Event = field(default_factory=threading.Event)
    lock_manager: OperationLockManager = field(default_factory=OperationLockManager)
    job_manager: JobManager = field(init=False)
    _cache_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    # Locks are never nested as _config_lock inside _cache_lock or the reverse. _mobile_lock is always taken
    # before either. No handheld or network call runs under _config_lock or _cache_lock.
    _config_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _mobile_lock: threading.RLock = field(default_factory=threading.RLock, repr=False)
    _sync_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _launch_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _launch_secret: str = field(default="", repr=False)
    _session_cookie: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)
    _pin_pairing: _WebPinPairing | None = field(default=None, repr=False)
    finder: Finder = field(default_factory=Finder, repr=False)
    handheld_side: HandheldSide | None = field(default=None, repr=False)
    announce_launch_links: bool = False
    _pages_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _open_pages: set[str] = field(default_factory=set, repr=False)
    _had_page: bool = field(default=False, repr=False)
    # Files copied from the handheld that the browser has not saved yet, by one-time ticket.
    _fetched_files: dict[str, tuple[Path, str]] = field(default_factory=dict, repr=False)
    demo_mods: dict[str, list[dict[str, Any]]] = field(default_factory=new_demo_mods, repr=False)
    demo_nexus_links: list[dict[str, Any]] = field(default_factory=new_demo_nexus_links, repr=False)
    demo_game_info: bool = False
    demo_update_found: bool = False
    demo_roms: list[dict[str, Any]] = field(default_factory=new_demo_roms)
    demo_computers: list[dict[str, Any]] = field(default_factory=demo_computers)
    rom_root: str = ""  # where the emulated games in the last list are
    demo_leftovers: list[dict[str, Any]] = field(default_factory=new_demo_leftovers)
    demo_skipped_saves: list[str] = field(default_factory=list)
    demo_backups: dict[str, dict[str, Any]] = field(default_factory=new_demo_backups)
    demo_old_backups: list[dict[str, Any]] = field(default_factory=new_demo_old_backups)
    demo_copied: dict[str, int] = field(default_factory=dict)  # backup -> how new it was when it was copied
    saves_find_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    saves_find_for: str = ""  # the handheld that the last search looked through
    looked_for_saves: bool = False  # since the app was started; a page that is loaded again does not look again
    _cached_overview: dict[str, Any] | None = field(default=None, repr=False)
    _cached_at: float = field(default=0.0, repr=False)
    _staging_tmp: tempfile.TemporaryDirectory[str] | None = field(default=None, repr=False)
    _staged_mods: dict[str, Path] = field(default_factory=dict, repr=False)
    _mobile_pairing_mgr: Any | None = field(default=None, repr=False)
    _mobile_tls_id: Any | None = field(default=None, repr=False)
    _mobile_tls_server: Any | None = field(default=None, repr=False)
    _mobile_tls_thread: threading.Thread | None = field(default=None, repr=False)
    # While Preview Mode is on: the real settings, and the real phone pairing with its listener.
    _real_config: CompanionConfig | None = field(default=None, repr=False)
    _real_phone: tuple[Any, Any, Any, Any] = field(default=(None, None, None, None), repr=False)
    mobile_bind_host: str = "0.0.0.0"
    mobile_port: int | None = None
    quit_app: Callable[[], None] | None = field(default=None, repr=False)  # closes the window and ends the program
    closing_for_update: bool = False
    _page_seen: bool = field(default=False, repr=False)
    _update_check: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        self.job_manager = JobManager(lock_manager=self.lock_manager)
        self.auto_backups = AutoBackups(self)
        self.playtime = Playtime(self)
        self.playnite = PlayniteImport(self)
        if self.demo_mode:
            self.set_preview(True)

    def set_preview(self, on: bool) -> None:
        """Turn Preview Mode on or off. It works on a copy of the settings, so nothing tried in it is kept."""
        with self._mobile_lock:
            if on and self._real_config is None and self.transport_override is None:
                self._real_phone = (
                    self._mobile_pairing_mgr, self._mobile_tls_id, self._mobile_tls_server, self._mobile_tls_thread
                )
                self._mobile_pairing_mgr = self._mobile_tls_id = None
                self._mobile_tls_server = self._mobile_tls_thread = None
                with self._config_lock:
                    self._real_config = self.config
                    self.config = copy.deepcopy(self.config)
                    self.config.practice = True  # type: ignore[misc]
            elif not on and self._real_config is not None:
                self._stop_mobile_tls_listener()
                (
                    self._mobile_pairing_mgr, self._mobile_tls_id, self._mobile_tls_server, self._mobile_tls_thread
                ) = self._real_phone
                self._real_phone = (None, None, None, None)
                with self._config_lock:
                    self.config, self._real_config = self._real_config, None
            self.demo_mode = on

    def real_config_snapshot(self) -> CompanionConfig:
        """Return a private copy of the settings that count, also while Preview Mode is on."""
        with self._config_lock:
            return copy.deepcopy(self._real_config or self.config)

    def note_page(self, page_id: str, *, is_open: bool) -> None:
        """Record that a browser page of this console opened or closed."""
        with self._pages_lock:
            if is_open and len(self._open_pages) < 100:
                self._open_pages.add(page_id[:64])
                self._had_page = True
            elif not is_open:
                self._open_pages.discard(page_id[:64])

    def all_pages_closed(self) -> bool:
        """Return True once at least one page has been open and none is open now."""
        with self._pages_lock:
            return self._had_page and not self._open_pages

    def had_a_page(self) -> bool:
        with self._pages_lock:
            return self._had_page

    def mint_launch_url(self) -> str:
        """Return a single-use link that signs one browser window in to this console."""
        with self._launch_lock:
            self._launch_secret = secrets.token_urlsafe(32)
            return f"http://127.0.0.1:{self.port}/launch?s={self._launch_secret}"

    def redeem_launch_secret(self, supplied: str) -> bool:
        with self._launch_lock:
            if not self._launch_secret or not secrets.compare_digest(
                supplied.encode("utf-8"), self._launch_secret.encode("utf-8")
            ):
                return False
            self._launch_secret = ""
        if self.announce_launch_links:
            print(f"To open another window, use this one-time link: {self.mint_launch_url()}", flush=True)
        return True

    @property
    def session_cookie_name(self) -> str:
        return f"ally_session_{self.port}"

    def demo_copy_backups(self) -> None:
        newest = max(b["at"] for b in self.demo_backups.values())
        self.demo_copied = {"ludusavi_latest": newest, **{b["snapshot_id"]: 1 for b in self.demo_old_backups}}

    def demo_copy_state(self) -> dict[str, str]:
        newest = max(b["at"] for b in self.demo_backups.values())
        copied = self.demo_copied.get("ludusavi_latest")
        return {
            "ludusavi_latest": "no" if copied is None else "yes" if copied == newest else "different",
            **{b["snapshot_id"]: "yes" if b["snapshot_id"] in self.demo_copied else "no" for b in self.demo_old_backups},
        }

    def config_snapshot(self) -> CompanionConfig:
        """Return a private copy of the settings, safe to pass to code that contacts the handheld."""
        with self._config_lock:
            return copy.deepcopy(self.config)

    def replace_config(self, cfg: CompanionConfig) -> None:
        with self._mobile_lock:
            mobile_state = getattr(self._mobile_tls_server, "mobile_state", None)
            with self._config_lock:
                self.config = cfg
                if mobile_state is not None:
                    mobile_state.config = cfg

    def edit_config(self) -> contextlib.AbstractContextManager[CompanionConfig]:
        return edit_config(self._config_lock, lambda: self.config)

    def update_config(self, work: Callable[[CompanionConfig], Any]) -> Any:
        return update_shared_config(self._config_lock, lambda: self.config, work)

    def game_info_on(self) -> bool:
        """Preview Mode has its own switch, so trying it does not change a real setting."""
        if self.demo_mode and self.transport_override is None:
            return self.demo_game_info
        return bool(self.config.game_info_enabled)

    def game_info_dir(self) -> Path:
        demo = self.demo_mode and self.transport_override is None
        return (self.get_staging_root() if demo else config_dir()) / "game-info"

    def update_status(self) -> dict[str, Any]:
        """Describe the newest version last seen. Once a day this also starts a quiet look at GitHub."""
        if self.demo_mode and self.transport_override is None:
            return {**demo_update_status(__version__, found=self.demo_update_found), "check_enabled": True}
        here = updates.find_install()
        on = bool(self.config.update_check_enabled)
        # A developer's checkout cannot update itself, so there is nothing to look for.
        if on and here.kind != "other" and updates.check_is_due() and self._update_check.acquire(blocking=False):

            def look() -> None:
                try:
                    updates.check_now(quiet=True)
                finally:
                    self._update_check.release()

            threading.Thread(target=look, name="ally-update-check", daemon=True).start()
        return {**updates.status(here), "check_enabled": on, "checking": self._update_check.locked()}

    def sync_preferences(self, transport: HandheldTransport) -> dict[str, Any] | None:
        """Sync preferences with the handheld; return None when another request is already doing so."""
        if not self._sync_lock.acquire(blocking=False):
            return None
        try:
            return self.update_config(lambda cfg: sync_bidirectional_state(transport, cfg=cfg, timeout=12))
        finally:
            self._sync_lock.release()

    def _stop_mobile_tls_listener(self) -> None:
        with self._mobile_lock:
            srv = self._mobile_tls_server
            self._mobile_tls_server = None
            self._mobile_tls_thread = None
        self._shut_phone_listener(srv)

    @staticmethod
    def _shut_phone_listener(srv: Any) -> None:
        if srv is not None:
            mstate = getattr(srv, "mobile_state", None)
            if mstate is not None and hasattr(mstate, "shutdown_event"):
                mstate.shutdown_event.set()
            with contextlib.suppress(Exception):
                srv.shutdown()
            with contextlib.suppress(Exception):
                srv.server_close()

    def stop_mobile_tls_server(self) -> None:
        self._stop_mobile_tls_listener()

    def should_track_sync_mutations(self) -> bool:
        """Return True when local preference edits should update sync_state.json."""
        if self.config.practice:
            return False
        if os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip():
            return True
        if self.demo_mode:
            return False
        return self.config.resolved_mode() == "local_handheld" or bool(self.config.host.strip())

    def get_mobile_pairing_context(self, *, start_listener: bool = False) -> tuple[Any, Any, list[str]]:
        """Initialize TLS identity (with LAN/Tailscale SANs), PairingManager, and optional in-process TLS listener."""
        try:
            from ..api.pairing import PairingManager
            from ..api.server import (
                DEFAULT_AGENT_PORT,
                DEFAULT_BRIDGE_PORT,
                create_mobile_server,
                detect_advertised_hosts,
            )
            from ..api.tls import create_tls_server_context, ensure_tls_identity
        except ModuleNotFoundError as exc:
            if (exc.name or "").split(".")[0] == "cryptography" or "cryptography" in str(exc):
                raise SafetyViolationError(pairing_part_missing()) from exc
            raise
        from ..config import config_dir

        with self._mobile_lock:
            with self._config_lock:
                role = "handheld" if self.config.resolved_mode() == "local_handheld" else "bridge"
            default_adv_port = DEFAULT_AGENT_PORT if role == "handheld" else DEFAULT_BRIDGE_PORT
            use_ephemeral = self.demo_mode and not os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip()
            base_dir = (self.get_staging_root() / "mobile_demo") if use_ephemeral else config_dir()
            hosts = detect_advertised_hosts(self.mobile_bind_host)

            self._mobile_tls_id = ensure_tls_identity(
                tls_dir=base_dir / "tls",
                common_name=f"Ally Companion ({role})",
                extra_hosts=hosts,
            )
            if self._mobile_pairing_mgr is None or getattr(self._mobile_pairing_mgr, "role", "") != role:
                self._stop_mobile_tls_listener()
                self._mobile_pairing_mgr = PairingManager(
                    role=role,
                    devices_path=base_dir / "paired_devices.json",
                )

            if start_listener and self._mobile_tls_server is None:
                target_port = (
                    int(self.mobile_port)
                    if self.mobile_port is not None
                    else (0 if use_ephemeral else default_adv_port)
                )
                try:
                    m_srv, _m_state = create_mobile_server(
                        role=role,
                        bind_host=self.mobile_bind_host,
                        port=target_port,
                        demo=self.demo_mode,
                        cfg=self.config,
                        config_lock=self._config_lock,
                        tls_dir=base_dir / "tls",
                        devices_path=base_dir / "paired_devices.json",
                        lock_manager=self.lock_manager,
                        job_manager=self.job_manager,
                        pairing_manager=self._mobile_pairing_mgr,
                        transport_override=self.transport_override,
                    )
                    m_thr = threading.Thread(
                        target=m_srv.serve_forever,
                        kwargs={"poll_interval": 0.25},
                        name="ally-web-mobile-tls",
                        daemon=True,
                    )
                    m_thr.start()
                    self._mobile_tls_server = m_srv
                    self._mobile_tls_thread = m_thr
                except OSError:
                    # External ally-companion agent/bridge process is already bound on default_adv_port;
                    # persisted 0o600 pending_session state allows seamless cross-process QR redemption.
                    pass

            if self._mobile_tls_server is not None:
                with contextlib.suppress(Exception):
                    self._mobile_tls_server.set_ssl_context(
                        create_tls_server_context(self._mobile_tls_id.cert_path, self._mobile_tls_id.key_path)
                    )
                adv_port = int(self._mobile_tls_server.server_address[1])
            else:
                adv_port = int(self.mobile_port) if self.mobile_port is not None else default_adv_port

            endpoints = [
                f"https://{('[' + h + ']') if (':' in h and not h.startswith('[')) else h}:{adv_port}"
                for h in hosts
            ]
            return self._mobile_pairing_mgr, self._mobile_tls_id, endpoints

    def rotate_mobile_tls_identity(self) -> dict[str, Any]:
        """Replace the phone listener's certificate and key. Every phone must be paired again afterwards."""
        with self._mobile_lock:
            _, current, _ = self.get_mobile_pairing_context()
            from ..api.server import detect_advertised_hosts
            from ..api.tls import create_tls_server_context, rotate_tls_identity

            rotated = rotate_tls_identity(
                tls_dir=current.cert_path.parent,
                common_name=f"Ally Companion ({self._mobile_pairing_mgr.role})",
                extra_hosts=detect_advertised_hosts(self.mobile_bind_host),
            )
            self._mobile_tls_id = rotated
            if self._mobile_tls_server is not None:
                self._mobile_tls_server.set_ssl_context(
                    create_tls_server_context(rotated.cert_path, rotated.key_path)
                )
                self._mobile_tls_server.mobile_state.tls_identity = rotated
            return {
                "ok": True,
                "spki_sha256": rotated.spki_sha256_b64url,
                "revoked_count": self._mobile_pairing_mgr.revoke_all(),
            }

    def make_transport(self) -> HandheldTransport:
        with self._config_lock:
            mode = self.config.resolved_mode()
            host = self.config.host
            user = self.config.ssh_user
            key = self.config.ssh_key
            port = self.config.port
            custom_emu = self.config.custom_emulation_root
        if self.transport_override is not None:
            with contextlib.suppress(AttributeError, TypeError):
                self.transport_override._ally_custom_emulation_root = custom_emu  # type: ignore[attr-defined]
            return self.transport_override
        tx: HandheldTransport
        if mode == "local_handheld":
            tx = LocalWindowsTransport()
        else:
            tx = SshTransport(host=host, ssh_user=user, ssh_key=key, port=port)
        with contextlib.suppress(AttributeError, TypeError):
            tx._ally_custom_emulation_root = custom_emu  # type: ignore[attr-defined]
        return tx

    def invalidate_cache(self) -> None:
        with self._cache_lock:
            self._cached_overview = None
            self._cached_at = 0.0

    def get_staging_root(self) -> Path:
        with self._cache_lock:
            if self._staging_tmp is None:
                self._staging_tmp = tempfile.TemporaryDirectory(prefix="ally_companion_web_")
            return Path(self._staging_tmp.name)

    def register_staged_mod(self, stage_id: str, path: Path) -> None:
        with self._cache_lock:
            self._staged_mods[stage_id] = path

    def get_staged_mod(self, stage_id: str) -> Path | None:
        with self._cache_lock:
            return self._staged_mods.get(stage_id)

    def pop_staged_mod(self, stage_id: str) -> Path | None:
        with self._cache_lock:
            return self._staged_mods.pop(stage_id, None)

    def keep_fetched_file(self, path: Path, sha256: str) -> str:
        """Keep one file until the browser asks for it, and return its ticket. An older one was never saved."""
        ticket = secrets.token_urlsafe(24)
        with self._cache_lock:
            left = [p for p, _ in self._fetched_files.values()]
            self._fetched_files = {ticket: (path, sha256)}
        for old in left:
            shutil.rmtree(old.parent, ignore_errors=True)
        return ticket

    def take_fetched_file(self, ticket: str) -> tuple[Path, str] | None:
        with self._cache_lock:
            return self._fetched_files.pop(ticket, None)

    def cleanup(self) -> None:
        self._stop_mobile_tls_listener()
        self._shut_phone_listener(self._real_phone[2])
        with self._cache_lock:
            self._staged_mods.clear()
            if self._staging_tmp is not None:
                try:
                    self._staging_tmp.cleanup()
                except OSError:
                    pass
                self._staging_tmp = None


def _pretend_update(rep: ProgressReporter) -> dict[str, Any]:
    """Show in Preview Mode what an update looks like."""
    for pct in range(0, 101, 10):
        rep.raise_if_cancelled()
        rep.update(pct=pct, stage="downloading", message="Downloading...")
        time.sleep(0.25)
    rep.update(message="Preview Mode: nothing was installed.")
    return {"ok": True, "preview": True}


def _wait_until_idle(state: ConsoleState, rep: ProgressReporter) -> LockLease:
    """Wait for every other task, then keep new ones from starting."""
    while True:
        rep.raise_if_cancelled()
        others = [
            j for j in state.job_manager.list_recent(100) if j.job_id != rep.job_id and j.status in ("queued", "running")
        ]
        doing = plain_operation_name(others[0].job_type) if others else ""
        if not others:
            try:
                return state.lock_manager.acquire("app.update", holder="desktop_web", job_id=rep.job_id)
            except OperationLockedError as exc:
                doing = plain_operation_name(exc.operation)
        rep.update(
            stage="waiting", message=f"Ready to install. Waiting for another task to finish{f': {doing}' if doing else ''}."
        )
        time.sleep(0.5)


def _which_handheld(cfg: CompanionConfig) -> str:
    return f"{cfg.active_device_id or ''}:{cfg.host or ''}"


def install_update(state: ConsoleState, wanted: str, rep: ProgressReporter, *, back: bool = False) -> dict[str, Any]:
    """Download the new version, or with ``back`` an earlier one, wait for other tasks, and hand over to the copy that replaces the files."""
    if state.quit_app is None:
        raise updates.UpdateError("Close this window, open Ally Companion from its icon, and update it there.")
    install = updates.find_install()
    refuse_when_open_twice(install)
    def say(**now: Any) -> None:
        rep.update(stage="downloading", **now)

    if back:
        ready = updates.prepare_earlier(install, wanted, say=say, stop=rep.raise_if_cancelled)
    else:
        ready = updates.prepare(install, say=say, stop=rep.raise_if_cancelled, accepted_version=wanted)
    lease = None
    try:
        lease = _wait_until_idle(state, rep)
        rep.raise_if_cancelled()
        refuse_when_open_twice(install)
        # From here on Stop has no effect. The page hides it as soon as it sees this stage.
        rep.update(stage="replacing", message="Installing. Ally Companion closes now and opens again by itself.")
        state.job_manager.closing_message = "Ally Companion is closing to update itself. Try again when it is open again."
        start_helper(install, ready["version"])
    except BaseException as exc:
        state.job_manager.closing_message = ""
        if lease is not None:
            lease.release()
        shutil.rmtree(install.work_dir, ignore_errors=True)
        if isinstance(exc, OSError):
            raise updates.UpdateError(
                f"The update could not be started: {exc.strerror or exc}. Nothing was changed, and this version still works."
            ) from exc
        raise
    # The lock is kept until the program ends, so nothing can start in between.
    state.closing_for_update = True
    closer = threading.Timer(2.0, state.quit_app)  # long enough for the page to show the last message
    closer.daemon = True
    closer.start()
    return {"ok": True, "version": ready["version"], "closing": True}


class CompanionHTTPServer(ThreadingHTTPServer):
    """Localhost multi-threaded HTTP server with expanded listen backlog for concurrent UI bursts."""

    request_queue_size = 64
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        bind_exclusive_http_server(self)

    def server_close(self) -> None:
        state: ConsoleState | None = getattr(self, "companion_state", None)
        if state is not None:
            state.cleanup()
        super().server_close()


def _can_host_run_local_handheld_mode() -> bool:
    """Return True only when this Web Console process is running on a Windows host."""
    return sys.platform == "win32"


def _demo_snapshot() -> dict[str, Any]:
    games = [
        {
            "store": "steam",
            "id": "413150",
            "name": "Stardew Valley",
            "drive": "C",
            "library": "C:\\Program Files (x86)\\Steam",
            "install_dir": "C:\\Program Files (x86)\\Steam\\steamapps\\common\\Stardew Valley",
            "size_bytes": 750 * 1024**2,
            "filesystem": "NTFS",
            "can_move_to_sd": True,
            "adapter": "smapi",
            "anti_cheat_protected": False,
        },
        {
            "store": "steam",
            "id": "1091500",
            "name": "Cyberpunk 2077",
            "drive": "C",
            "library": "C:\\Program Files (x86)\\Steam",
            "install_dir": "C:\\Program Files (x86)\\Steam\\steamapps\\common\\Cyberpunk 2077",
            "size_bytes": 82 * 1024**3,
            "filesystem": "NTFS",
            "can_move_to_sd": True,
            "adapter": "cyberpunk",
            "anti_cheat_protected": False,
        },
        {
            "store": "xbox",
            "id": "HaloInfinite",
            "name": "Halo Infinite",
            "drive": "C",
            "library": "C:\\XboxGames",
            "install_dir": "C:\\XboxGames\\Halo Infinite",
            "size_bytes": 55 * 1024**3,
            "filesystem": "NTFS",
            "can_move_to_sd": False,
            "adapter": "generic",
            "anti_cheat_protected": False,
        },
    ]
    excluded = [
        {
            "store": "steam",
            "id": "anti-cheat-demo",
            "name": "Example Online Game",
            "drive": "C",
            "anti_cheat_protected": True,
            "user_excluded": False,
            "exclude_reason": "Protected online/anti-cheat title (kept locked for account safety)",
        },
    ]
    demo_hw_profile = classify_handheld_profile(
        manufacturer="ASUSTeK COMPUTER INC.",
        model="ROG Ally X RC72LA_RC72LA",
        system_family="ROG Ally",
        baseboard_product="RC72LA",
        total_ram_bytes=24 * 1024**3,
    ).to_dict()
    return {
        "mode": "demo",
        "handheld_profile": demo_hw_profile,
        "hardware": {
            "friendly_name": "ASUS ROG Ally / Ally X (Preview Mode)",
            "model": "Preview Profile",
            "total_ram_gb": 24.0,
            "os_caption": "Windows 11 Home",
            "advisories": [],
            "handheld_profile": demo_hw_profile,
        },
        "environment": {
            "volumes": [
                {
                    "letter": "C",
                    "fs": "NTFS",
                    "label": "OS",
                    "free_bytes": 420 * 1024**3,
                    "total_bytes": 1000 * 1024**3,
                },
                {
                    "letter": "D",
                    "fs": "exFAT",
                    "label": "microSD",
                    "free_bytes": 210 * 1024**3,
                    "total_bytes": 256 * 1024**3,
                },
            ],
            "steam_libraries": ["C:\\Program Files (x86)\\Steam", "D:\\SteamLibrary"],
            "xbox_roots": ["C:\\XboxGames"],
            "emulation_roots": ["D:\\Emulation"],
            "backup_root": "D:\\AllyCompanion",
        },
        "system": {
            "battery_percent": 82,
            "on_ac": False,
            "defender_enabled": True,
            "realtime_protection": True,
            "fast_startup_enabled": False,
            "sshd_status": "Not needed in preview",
            "sshd_start_type": "Manual",
            "bios_version": "RC72LA.313",
            "gpu_name": "AMD Radeon Graphics",
            "gpu_driver_version": "32.0.12011.1001",
            "smart_app_control": "off",
            "disk_health_summary": "Healthy",
        },
        "presets_current": {
            "is_admin": False,
            "fast_startup_enabled": False,
            "all_schemes_hibernate": True,
            "bag_safe_wake_guard_enabled": True,
            "has_backup": True,
        },
        "capabilities_probe": {
            "ludusavi_installed": True,
            "ludusavi_path": "C:\\Program Files\\ludusavi\\ludusavi.exe",
            "retroarch_installed": True,
            "emulation_has_roms": True,
            "installed_mod_loaders": ["SMAPI"],
            "nxm_handler_registered": False,
            "tailscale_installed": True,
            "tailscale_service": "Running",
            "tailscale_backend_state": "Running",
            "tailscale_ips": ["100.64.0.10"],
        },
        "streaming": {
            "detected": {
                "moonlight": True,
                "xbox_app_installed": True,
                "greenlight": False,
                "chiaki_ng": True,
                "ps_remote_play": False,
                "emudeck": True,
                "es_de": True,
            },
            "emulation_roots": ["D:\\Emulation"],
        },
        "warnings": [],
        "games": games,
        "all_games": games,
        "excluded": excluded,
    }


def _chosen_saves(body: dict[str, Any]) -> tuple[list[str], dict[str, list[str]]]:
    """Read which games, and which single saves, the browser asked to back up."""
    games, parts = body.get("games") or [], body.get("parts") or {}
    if not isinstance(games, list) or not isinstance(parts, dict) or len(games) + len(parts) > 5000:
        raise SafetyViolationError("The list of chosen saves is not valid.")
    if not all(isinstance(ids, list) for ids in parts.values()):
        raise SafetyViolationError("The list of chosen saves is not valid.")
    return [str(g) for g in games], {str(n): [str(i) for i in ids] for n, ids in parts.items() if ids}


class AllyCompanionHandler(BaseHTTPRequestHandler):
    server_version = f"AllyCompanion/{__version__}"
    _took_body = False

    @property
    def state(self) -> ConsoleState:
        return self.server.companion_state  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_security_headers(self, *, cache_control: str = "no-store", script_nonce: str = "") -> None:
        csp = CSP_HEADER_VALUE
        if script_nonce:
            csp = csp.replace("script-src 'none'", f"script-src 'nonce-{script_nonce}'")
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", csp)

    def _has_session_cookie(self) -> bool:
        wanted = self.state.session_cookie_name
        for part in (self.headers.get("Cookie") or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == wanted and secrets.compare_digest(
                value.encode("utf-8", errors="replace"), self.state._session_cookie.encode("utf-8")
            ):
                return True
        return False

    def _send_html(
        self,
        status: int,
        html_text: str,
        *,
        script_nonce: str = "",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = html_text.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for hk, hv in (extra_headers or {}).items():
            self.send_header(hk, hv)
        self._send_security_headers(script_nonce=script_nonce)
        self.end_headers()
        self._write_bytes(body)

    def _write_bytes(self, raw: bytes) -> None:
        try:
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _is_valid_origin(self) -> bool:
        expected_host = f"127.0.0.1:{self.state.port}"
        host_hdr = (self.headers.get("Host") or "").strip().lower()
        if not host_hdr or host_hdr not in (expected_host, f"localhost:{self.state.port}"):
            return False
        for hdr_name in ("Origin", "Referer"):
            val = (self.headers.get(hdr_name) or "").strip()
            if val:
                parsed = urllib.parse.urlparse(val)
                if (
                    parsed.scheme != "http"
                    or parsed.hostname not in ("127.0.0.1", "localhost")
                    or parsed.port != self.state.port
                ):
                    return False
        return True

    def _check_auth(self) -> bool:
        if not self._is_valid_origin():
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Blocked cross-origin request."})
            return False
        token = (self.headers.get("X-Ally-Token") or "").strip()
        if not secrets.compare_digest(token, self.state.token):
            self._send_json(HTTPStatus.UNAUTHORIZED, {"error": "Ally Companion was started again since this page was opened. Close this page, then open the app."})
            return False
        return True

    def _send_json(self, status: int, payload: Any) -> None:
        send_http_json_response(self, status, payload)

    def _send_binary(
        self,
        status: int,
        payload: bytes,
        *,
        content_type: str = "application/octet-stream",
        filename: str = "",
        extra_headers: dict[str, str] | None = None,
        cache_control: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        if filename:
            self.send_header("Content-Disposition", content_disposition(filename))
        for hk, hv in (extra_headers or {}).items():
            self.send_header(hk, hv)
        self._send_security_headers(cache_control=cache_control)
        self.end_headers()
        self._write_bytes(payload)

    def _send_file(self, local_file: Path, *, filename: str, extra_headers: dict[str, str]) -> None:
        with local_file.open("rb") as fh:
            size = os.fstat(fh.fileno()).st_size
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", content_disposition(filename))
            for hk, hv in extra_headers.items():
                self.send_header(hk, hv)
            self._send_security_headers()
            self.end_headers()
            # Headers are out, so a dropped connection must not turn into a second (error) response.
            with contextlib.suppress(BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                shutil.copyfileobj(fh, self.wfile, DEFAULT_STREAM_CHUNK_BYTES)

    def finish(self) -> None:
        """Close the connection, but not while the browser is still sending a file that was refused.

        It would lose the answer then, and show a broken connection instead of saying what is wrong.
        """
        if getattr(self, "command", "") == "POST" and not self._took_body and self.headers.get("Content-Length") not in (None, "0"):
            with contextlib.suppress(OSError, ValueError):
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_WR)
                self.connection.settimeout(1)
                end = time.monotonic() + 4
                while time.monotonic() < end and self.connection.recv(1 << 20):
                    pass
        super().finish()

    def _read_json(self) -> dict[str, Any]:
        raw_len = (self.headers.get("Content-Length") or "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length < 0 or length > 2 * 1024 * 1024:
            raise ValueError("Request body size out of bounds.")
        if length == 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="strict")
        self._took_body = True
        try:
            parsed = json.loads(raw) if raw.strip() else {}
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid JSON request body.") from exc
        if not isinstance(parsed, dict):
            raise ValueError("JSON request body must be an object.")  # noqa: TRY004
        return parsed

    def _stream_body_to_file(
        self,
        dest_file: Path,
        *,
        max_bytes: int,
        chunk_size: int = DEFAULT_STREAM_CHUNK_BYTES,
    ) -> tuple[int, str]:
        raw_len = (self.headers.get("Content-Length") or "").strip()
        if not raw_len:
            raise ValueError("Content-Length header is required for streamed file upload.")
        try:
            total_len = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if total_len < 0 or total_len > max_bytes:
            raise SafetyViolationError(
                f"This file is too large to send: {total_len / 1024**3:.1f} GiB. The limit is {max_bytes / 1024**3:.1f} GiB."
            )

        dest_file.parent.mkdir(parents=True, exist_ok=True)
        hasher = hashlib.sha256()
        remaining = total_len
        written = 0
        step = max(4096, int(chunk_size))
        with dest_file.open("wb") as wfh:
            while remaining > 0:
                chunk = self.rfile.read(min(step, remaining))
                if not chunk:
                    raise ValueError("Client connection closed before upload completed.")
                wfh.write(chunk)
                hasher.update(chunk)
                written += len(chunk)
                remaining -= len(chunk)
        self._took_body = True
        return written, hasher.hexdigest()

    def _send_operational_json(self, payload: dict[str, Any]) -> None:
        if payload.get("ok") is False:
            err_msg = str(
                payload.get("error")
                or payload.get("output")
                or payload.get("stderr")
                or payload.get("message")
                or "Operation failed."
            ).strip()
            out = dict(payload)
            out.setdefault("error", err_msg)
            self._send_json(HTTPStatus.BAD_REQUEST, out)
            return
        self._send_json(HTTPStatus.OK, payload)

    def _change(self, lock: str, is_dry: bool, work: Callable[[], dict[str, Any]], *, forget: bool = True) -> None:
        """Send what ``work`` answers. Unless it is a preview, nothing else runs meanwhile and old answers are forgotten."""
        with contextlib.nullcontext() if is_dry else self.state.lock_manager.acquire(lock, holder="desktop_web"):
            out = work()
        if forget and not is_dry:
            self.state.invalidate_cache()
        self._send_operational_json(out)

    def _start_job(self, name: str, work: Callable[[ProgressReporter], dict[str, Any]], *, needs_lock: bool = True) -> None:
        job = self.state.job_manager.submit(name, work, needs_lock=needs_lock)
        self._send_json(HTTPStatus.OK, {"ok": True, "async": True, "job": job.to_dict()})

    def _public_config(self) -> dict[str, Any]:
        with self.state._config_lock:
            cfg = self.state.config
            return {
                "load_warning": str(getattr(cfg, "load_warning", "") or ""),
                "mode": cfg.mode,
                "host": cfg.host,
                "ssh_user": cfg.ssh_user,
                "ssh_key": cfg.ssh_key,
                "port": cfg.port,
                "data_root": cfg.data_root,
                "xbox_remote_play_client": cfg.xbox_remote_play_client,
                "pc_streaming_host": cfg.pc_streaming_host,
                "hidden_features": list(cfg.hidden_features or []),
                "enabled_features": list(cfg.enabled_features or []),
                "custom_emulation_root": cfg.custom_emulation_root,
                "mobile_enabled": bool(cfg.mobile_enabled),
                "nxm_handler_registered": bool(cfg.nxm_handler_registered),
                "game_info_enabled": self.state.game_info_on(),
                "look_for_saves_at_start": self.state.config.look_for_saves_at_start,
                "looked_for_saves": self.state.looked_for_saves,
                "devices": cfg.get_devices(),
                "active_device_id": cfg.active_device_id,
                "custom_mod_targets": list(cfg.custom_mod_targets or []),
                "nexus_api_key_configured": bool(cfg.nexus_api_key.strip()),
                "nexus_api_key_masked": mask_secret_key(cfg.nexus_api_key),
                "can_run_local_handheld_mode": _can_host_run_local_handheld_mode(),
            }

    def _effective_capabilities_config(self) -> Any:
        """Return a config view using ephemeral staging TLS paths when running unconfigured demo mode."""
        use_ephemeral = self.state.demo_mode and not os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip()
        cfg = self.state.config_snapshot()
        if not use_ephemeral:
            return cfg
        return {
            "config_directory": str(self.state.get_staging_root() / "mobile_demo"),
            "host": cfg.host,
            "data_root": cfg.data_root,
            "nexus_api_key": cfg.nexus_api_key,
            "excluded_games": list(cfg.excluded_games or []),
            "custom_mod_targets": list(cfg.custom_mod_targets or []),
            "pc_streaming_host": cfg.pc_streaming_host,
            "hidden_features": list(cfg.hidden_features or []),
            "enabled_features": list(cfg.enabled_features or []),
            "custom_emulation_root": cfg.custom_emulation_root,
            "mobile_enabled": cfg.mobile_enabled,
            "nxm_handler_registered": cfg.nxm_handler_registered,
        }

    def _last_saved_overview(self) -> dict[str, Any] | None:
        """Return what the handheld looked like last time, without contacting it, or ``None``."""
        if self.state.demo_mode or not self.state.should_track_sync_mutations():
            return None
        cfg = self.state.config_snapshot()
        if cfg.resolved_mode() != "remote_ssh" or not cfg.host.strip():
            return None
        saved: dict[str, Any] | None = None
        with contextlib.suppress(SafetyViolationError, OSError, ValueError):
            saved = load_cached_handheld_snapshot(cfg=cfg)
        if not isinstance(saved, dict) or not saved.get("hardware"):
            return None
        return {
            **saved,
            "capabilities": inspect_capabilities(None, cfg, snapshot=saved),
            "all_games": saved.get("all_games")
            or [
                g
                for g in (list(saved.get("games") or []) + list(saved.get("excluded") or []))
                if isinstance(g, dict) and g.get("store") != "custom"
            ],
            "mode": "remote_ssh",
            "config": self._public_config(),
            "connection": {"ok": False, "message": "Connecting to the handheld."},
            "is_offline_cache": True,
            "is_connecting": True,
            "sync_status": {"state": "connecting", "label": "Showing last visit"},
            "presets": PRESET_DEFINITIONS,
            "jobs": [j.to_dict() for j in self.state.job_manager.list_recent(10)],
            "warnings": [],
        }

    def _offline_overview(self, probe: dict[str, Any], resolved_mode: str) -> dict[str, Any]:
        """Describe a handheld that cannot be read right now, using its last visit when there is one."""
        advice = " ".join([str(probe.get("message") or ""), *(probe.get("tips") or [])]).strip()
        can_use_disk_cache = self.state.should_track_sync_mutations()
        cached_offline = None
        if can_use_disk_cache and resolved_mode == "remote_ssh":
            with contextlib.suppress(SafetyViolationError, OSError, ValueError):
                cached_offline = load_cached_handheld_snapshot(cfg=self.state.config_snapshot())
        if isinstance(cached_offline, dict) and cached_offline.get("hardware"):
            offline_games = [
                g for g in (list(cached_offline.get("games") or []) + list(cached_offline.get("excluded") or []))
                if isinstance(g, dict) and g.get("store") != "custom"
            ]
            offline_warnings = list(cached_offline.get("warnings") or [])
            offline_msg = advice
            if not offline_msg or probe.get("error_code") in ("no_answer", "refused"):
                offline_msg = "The handheld is not answering, so this is how it looked last time. Wake it up, then choose Refresh."
            if offline_msg not in offline_warnings:
                offline_warnings.insert(0, offline_msg)
            offline_caps = inspect_capabilities(None, self.state.config_snapshot(), snapshot=cached_offline)
            return {
                **cached_offline,
                "capabilities": offline_caps,
                "all_games": cached_offline.get("all_games") or offline_games,
                "mode": resolved_mode,
                "config": self._public_config(),
                "connection": probe,
                "is_offline_cache": True,
                "sync_status": {
                    "state": "offline_cached",
                    "cached_at": str(cached_offline.get("cached_at") or ""),
                    "label": "Showing last visit",
                },
                "presets": PRESET_DEFINITIONS,
                "jobs": [j.to_dict() for j in self.state.job_manager.list_recent(10)],
                "warnings": offline_warnings,
            }
        disc_caps = inspect_capabilities(None, self.state.config_snapshot(), snapshot={})
        disconnected = {
            "mode": resolved_mode,
            "config": self._public_config(),
            "connection": probe,
            "is_offline_cache": False,
            "sync_status": {"state": "disconnected", "label": "Not Connected"},
            "hardware": {"friendly_name": "Handheld Not Connected", "os_caption": ""},
            "environment": {"volumes": [], "emulation_roots": []},
            "system": {},
            "capabilities": disc_caps,
            "games": [],
            "all_games": [],
            "excluded": [],
            "presets": PRESET_DEFINITIONS,
            "jobs": [j.to_dict() for j in self.state.job_manager.list_recent(10)],
            "warnings": [
                advice or "Open Setup Wizard to pair and connect your handheld."
            ],
        }
        return disconnected

    def _collect_cached_or_fresh_overview(self, *, force: bool = False) -> dict[str, Any]:
        if self.state.demo_mode and self.state.transport_override is None:
            snap = _demo_snapshot()
            snap["capabilities"] = inspect_capabilities(
                None,
                self._effective_capabilities_config(),
                snapshot=snap,
            )
            snap["config"] = self._public_config()
            snap["presets"] = PRESET_DEFINITIONS
            snap["jobs"] = [j.to_dict() for j in self.state.job_manager.list_recent(10)]
            snap["connection"] = {"ok": True, "mode": "demo"}
            return snap

        cached: dict[str, Any] | None = None
        with self.state._cache_lock:
            now = time.monotonic()
            if (
                not force
                and self.state._cached_overview is not None
                and (now - self.state._cached_at) < self.state.cache_ttl_seconds
            ):
                cached = dict(self.state._cached_overview)
        if cached is not None:
            cached["capabilities"] = inspect_capabilities(None, self.state.config_snapshot(), snapshot=cached)
            cached["config"] = self._public_config()
            cached["jobs"] = [j.to_dict() for j in self.state.job_manager.list_recent(10)]
            return cached

        transport = self.state.make_transport()
        cfg_at_start = self.state.config_snapshot()

        def read(cfg: CompanionConfig) -> dict[str, Any]:
            return collect_overview_snapshot(
                transport,
                preferred_data_root=cfg.data_root,
                user_excluded=list(cfg.excluded_games or []),
                mode_hint=cfg.resolved_mode(),
                config=cfg,
            )

        # Every question to a handheld needs a connection of its own, which takes about a second. So the long one starts
        # right away, beside the check and the sync. It only reads, and what it says is not used when the check fails.
        early = _in_background(lambda: read(cfg_at_start)) if cfg_at_start.resolved_mode() == "remote_ssh" else None
        probe = transport.probe()
        with self.state._config_lock:
            resolved_mode = self.state.config.resolved_mode()
            excluded_games = list(self.state.config.excluded_games or [])
            custom_targets = list(self.state.config.custom_mod_targets or [])

        if not probe.get("ok"):
            return self._offline_overview(probe, resolved_mode)

        can_persist_sync = self.state.should_track_sync_mutations()
        sync_meta: dict[str, Any] = {"state": "local" if resolved_mode == "local_handheld" else "connected", "label": "Local" if resolved_mode == "local_handheld" else "Connected"}
        if can_persist_sync and resolved_mode == "remote_ssh":
            with contextlib.suppress(SafetyViolationError, OSError, ValueError, RuntimeError):
                s_out = self.state.sync_preferences(transport) or {}
                with self.state._config_lock:
                    excluded_games = list(self.state.config.excluded_games or [])
                    custom_targets = list(self.state.config.custom_mod_targets or [])
                if s_out.get("ok"):
                    sync_meta = {
                        "state": "synced",
                        "synced_at": str(s_out.get("synced_at") or ""),
                        "label": "Synced",
                    }

        cfg_for_snap = self.state.config_snapshot()
        # The sync can bring other settings, such as another folder for backups. Then what was read no longer fits.
        snap: dict[str, Any] = {}
        if early is not None and asdict(cfg_for_snap) == asdict(cfg_at_start):
            with contextlib.suppress(Exception):
                snap = early()
        # The early question may have come a moment before the handheld was awake. By now it has answered twice.
        if not snap or (snap.get("system") or {}).get("raw_error"):
            snap = read(cfg_for_snap)
        if (snap.get("system") or {}).get("raw_error"):
            # The handheld answered, then went away. An empty result here would look like an empty handheld.
            lost = {
                **probe,
                "ok": False,
                "message": "The connection dropped while reading the handheld. Wake it up, then choose Refresh.",
            }
            return self._offline_overview(lost, resolved_mode)
        active_games = list(snap.get("games") or [])
        if custom_targets:
            from ..features.mods.discovery import classify_moddable_games

            reclassified = classify_moddable_games(
                active_games + list(snap.get("excluded") or []),
                user_excluded=excluded_games,
                custom_targets=custom_targets,
            )
            snap["games"] = reclassified["active"]
            snap["excluded"] = reclassified["excluded"]
            snap["capabilities"] = inspect_capabilities(None, self.state.config_snapshot(), snapshot=snap)

        all_games = [
            g for g in (list(snap.get("games") or []) + list(snap.get("excluded") or []))
            if g.get("store") != "custom"
        ]
        payload = {
            **snap,
            "all_games": all_games,
            "mode": "demo" if self.state.demo_mode else resolved_mode,
            "config": self._public_config(),
            "connection": probe,
            "is_offline_cache": False,
            "sync_status": sync_meta,
            "jobs": [j.to_dict() for j in self.state.job_manager.list_recent(10)],
        }
        if can_persist_sync and resolved_mode == "remote_ssh" and not self.state.demo_mode:
            with contextlib.suppress(SafetyViolationError, OSError, ValueError):
                save_cached_handheld_snapshot(payload, cfg=self.state.config_snapshot())
        with self.state._cache_lock:
            self.state._cached_overview = dict(payload)
            self.state._cached_at = time.monotonic()
        self.state.playtime.games_changed(cfg_for_snap, transport, all_games)
        return payload

    def _last_known_overview(self) -> dict[str, Any]:
        """The newest overview without asking the handheld: from memory, else the copy kept for when it sleeps."""
        with self.state._cache_lock:
            if self.state._cached_overview:
                return dict(self.state._cached_overview)
        if self.state.should_track_sync_mutations():
            with contextlib.suppress(SafetyViolationError, OSError, ValueError):
                cfg = self.state.config_snapshot()
                kept = load_cached_handheld_snapshot(cfg=cfg) if cfg.resolved_mode() == "remote_ssh" else None
                if isinstance(kept, dict):
                    return kept
        return {}

    def _game_facts(self, transport: HandheldTransport, data_root: str) -> dict[str, Any]:
        """When the listed games were last played, for how long, and where their saves are. A part that fails stays unknown."""
        known = self._last_known_overview()
        games = [g for g in known.get("all_games") or known.get("games") or [] if isinstance(g, dict)]
        steam_path = str((known.get("environment") or {}).get("steam_path") or "")
        cfg = self.state.config_snapshot()
        problems: list[str] = []

        def backups() -> dict[str, Any] | None:
            listing = list_save_snapshots(transport, preferred_data_root=data_root)
            return listing.get("last_backups") if listing.get("ok") else None

        with ThreadPoolExecutor(max_workers=3) as pool:
            played = pool.submit(read_playtime, transport, cfg=cfg)
            asked = {
                "steam": pool.submit(read_steam_times, transport, steam_path=steam_path, games=games),
                "backups": pool.submit(backups),
            }
        found: dict[str, Any] = {"steam": None, "backups": None}
        for part, job in asked.items():
            try:
                found[part] = job.result()
            except (OSError, RuntimeError, ValueError) as exc:
                problems.append(str(exc))
        counted = played.result() if played.exception() is None else read_playtime(None, cfg=cfg)
        out = game_facts(games, scan=load_scan(cfg)["scan"], totals=self.state.playnite.totals(cfg), tracked=counted["tracked"],
                         sessions=self.state.playnite.sessions(cfg, counted["sessions"]), **found)
        return {"ok": True, **out, "notes": [*problems, *out["notes"]]}

    def _handle_sse_events(self, query: dict[str, list[str]]) -> None:
        job_id = (query.get("job_id", [""])[0] or "").strip() or None
        max_events_raw = (query.get("max_events", ["0"])[0] or "0").strip()
        try:
            max_events = max(0, int(max_events_raw))
        except ValueError:
            max_events = 0

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self._send_security_headers()
        self.end_headers()

        sent = 0
        with self.state.job_manager.subscription(job_id=job_id) as sub_q:
            while not self.state.shutdown_event.is_set():
                try:
                    ev = sub_q.get(timeout=5.0)
                    line = f"data: {json.dumps(ev)}\n\n".encode()
                    self.wfile.write(line)
                    self.wfile.flush()
                    sent += 1
                    job_status = str((ev.get("job") or {}).get("status") or "")
                    if (max_events and sent >= max_events) or (
                        job_id and job_status in ("completed", "failed", "cancelled")
                    ):
                        break
                except queue.Empty:
                    self.wfile.write(b": keepalive\n\n")
                    self.wfile.flush()
                    if max_events:
                        break
                except (BrokenPipeError, ConnectionResetError):
                    break

    def do_GET(self) -> None:
        if not self._is_valid_origin():
            self._send_json(HTTPStatus.FORBIDDEN, {"error": "Invalid Host/Origin."})
            return

        parsed_url = urllib.parse.urlparse(self.path)
        path = parsed_url.path
        query = urllib.parse.parse_qs(parsed_url.query)

        if path == "/launch":
            if not self.state.redeem_launch_secret(query.get("s", [""])[0]):
                self._send_html(HTTPStatus.FORBIDDEN, _LOCKED_PAGE)
                return
            # A page rather than a redirect: browsers withhold SameSite=Strict cookies on a redirect that
            # another site started, but send them when this page itself navigates to "/".
            cookie = (
                f"{self.state.session_cookie_name}={self.state._session_cookie}; "
                "Path=/; HttpOnly; SameSite=Strict"
            )
            light, dark = backgrounds(clean_appearance(self.state.config_snapshot().appearance))
            self._send_html(HTTPStatus.OK, _LAUNCH_PAGE.format(light=light, dark=dark, icon=app_icon()), extra_headers={"Set-Cookie": cookie})
            return

        if path in ("/", "/index.html"):
            if not self._has_session_cookie():
                self._send_html(HTTPStatus.FORBIDDEN, _LOCKED_PAGE)
                return
            auto_wiz = self.state.open_setup_wizard or (query.get("wizard", ["0"])[0] == "1")
            nonce = secrets.token_urlsafe(18)
            self._send_html(
                HTTPStatus.OK,
                render_console_html(
                    self.state.token,
                    auto_open_wizard=auto_wiz,
                    csp_nonce=nonce,
                    appearance=self.state.config_snapshot().appearance,
                ),
                script_nonce=nonce,
            )
            return

        if path == "/api/transfer/ready":
            self._send_fetched_file(query.get("ticket", [""])[0])
            return

        if not self._check_auth():
            return

        try:
            if path == "/api/overview":
                if query.get("cached", ["0"])[0] == "1":
                    self._send_json(HTTPStatus.OK, {"snapshot": self._last_saved_overview()})
                    return
                force = query.get("force", ["0"])[0] == "1"
                self._send_json(HTTPStatus.OK, self._collect_cached_or_fresh_overview(force=force))
                return

            if path == "/api/setup/preflight":
                with self.state._config_lock:
                    cfg_copy = CompanionConfig(**export_sanitized_config(self.state.config))
                self._send_json(
                    HTTPStatus.OK,
                    run_local_preflight(cfg_copy, ssh_dir=self.state.ssh_dir),
                )
                return

            if path == "/api/setup/bootstrap-bundle":
                subnet = (query.get("allowed_subnet", [""])[0] or "").strip()
                inc_ts = query.get("include_tailscale", ["1"])[0] != "0"
                inc_app = query.get("include_local_app", ["1"])[0] != "0"
                key_info = ensure_companion_ssh_key(ssh_dir=self.state.ssh_dir)
                zip_bytes = build_handheld_bootstrap_bundle(
                    key_info["public_key"],
                    allowed_subnet=subnet,
                    include_tailscale=inc_ts,
                    include_local_app=inc_app,
                )
                self._send_binary(
                    HTTPStatus.OK,
                    zip_bytes,
                    content_type="application/zip",
                    filename="Pair-This-Handheld.zip",
                )
                return

            if path == "/api/connect/look":
                self._send_json(HTTPStatus.OK, self.state.finder.look())
                return

            if path == "/api/connect/networks":
                self._send_json(HTTPStatus.OK, {"ok": True, "networks": connected_networks()})
                return

            if path == "/api/connect/handheld":
                side = self.state.handheld_side
                self._send_json(HTTPStatus.OK, side.status() if side else {"ok": True, "stage": "off", "problem": ""})
                return

            if path == "/api/setup/handheld-app-status":
                if self.state.demo_mode and self.state.transport_override is None:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "installed": True,
                            "installed_version": __version__,
                            "expected_version": __version__,
                            "up_to_date": True,
                            "update_available": False,
                            "configured_mode": "local_handheld",
                        },
                    )
                    return
                self._send_operational_json(
                    inspect_handheld_local_app_status(self.state.make_transport())
                )
                return

            if path == "/api/updates":
                self._send_json(HTTPStatus.OK, self.state.update_status())
                return

            if path == "/api/config/export":
                with self.state._config_lock:
                    exported = export_sanitized_config(self.state.config, include_nexus_key=False)
                self._send_json(HTTPStatus.OK, exported)
                return

            if path == "/api/jobs":
                jobs = [j.to_dict() for j in self.state.job_manager.list_recent(25)]
                self._send_json(HTTPStatus.OK, {"ok": True, "jobs": jobs})
                return

            if path == "/api/jobs/events":
                self._handle_sse_events(query)
                return

            if path == "/api/help/reference":
                self._send_json(HTTPStatus.OK, {"ok": True, "sections": get_help_reference()})
                return

            if path == "/api/mobile/devices":
                pm, tls_id, endpoints = self.state.get_mobile_pairing_context()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "role": pm.role,
                        "spki_sha256": tls_id.spki_sha256_b64url,
                        "endpoints": endpoints,
                        "devices": pm.list_devices(include_revoked=False),
                    },
                )
                return

            if path == "/api/mods/guides":
                adapter = (query.get("adapter", [""])[0] or "").strip()
                self._send_json(HTTPStatus.OK, {"ok": True, "guides": get_mod_guides(adapter)})
                return

            if path == "/api/mods/guide-form":
                game, steam = query.get("game", [""])[0], query.get("steam", [""])[0]
                self._send_json(HTTPStatus.OK, {
                    "own": not self.state.demo_mode and own_guides.own(game, steam) is not None, "guide": own_guides.describe_form(game, rules_for(game, steam), steam),
                })
                return

            if path == "/api/mods/guide-status":
                self._send_json(HTTPStatus.OK, own_guides.status(enabled=self.state.config.guide_fetch_enabled))
                return

            if path == "/api/mods/catalog":
                adapter = (query.get("adapter", ["generic"])[0] or "generic").strip()
                q_str = (query.get("q", [""])[0] or "").strip()
                live = query.get("live", ["0"])[0] == "1"
                game_name = (query.get("game", [""])[0] or "").strip()[:200]
                steam_id = (query.get("steam", [""])[0] or "").strip()
                found = search_mods(adapter, game_name, q_str[:200], online=live, steam_id=steam_id)
                self._send_json(HTTPStatus.OK, {"ok": True, **found})
                return

            if path == "/api/mods/nexus-links":
                is_demo = self.state.demo_mode and self.state.transport_override is None
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "links": self.state.demo_nexus_links if is_demo else waiting_links(),
                        "preview": is_demo,
                        "has_key": is_demo or bool(self.state.config_snapshot().nexus_api_key.strip()),
                    },
                )
                return

            if path == "/api/mods/nexus-lookup":
                raw_url = (query.get("url", [""])[0] or "").strip()
                domain = (query.get("domain", [""])[0] or "").strip().lower()
                mod_id = (query.get("mod_id", [""])[0] or "").strip()
                if raw_url:
                    cand_url = (
                        f"https://{raw_url}"
                        if not raw_url.lower().startswith(("http://", "https://"))
                        else raw_url
                    )
                    parsed_nx = urllib.parse.urlparse(cand_url)
                    host_nx = (parsed_nx.hostname or "").lower()
                    parts = [p for p in (parsed_nx.path or "").split("/") if p]
                    if (
                        (host_nx == "nexusmods.com" or host_nx.endswith(".nexusmods.com"))
                        and len(parts) >= 3
                        and parts[1].lower() == "mods"
                    ):
                        domain = parts[0].strip().lower()
                        mod_id = parts[2].strip()
                with self.state._config_lock:
                    api_key = self.state.config.nexus_api_key.strip()
                if self.state.demo_mode and self.state.transport_override is None:
                    if not api_key:
                        raise SafetyViolationError(
                            "Save a personal Nexus Mods API key first to look up Nexus mod metadata."
                        )
                    import re as _re

                    if not _re.fullmatch(r"[a-z0-9_-]{2,64}", domain):
                        raise SafetyViolationError(f"Invalid Nexus game domain: {domain!r}")
                    if not _re.fullmatch(r"\d{1,12}", mod_id):
                        raise SafetyViolationError(f"Invalid Nexus mod ID: {mod_id!r}")
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "mod": {
                                "domain": domain,
                                "mod_id": int(mod_id),
                                "name": f"Sample Nexus Mod #{mod_id}",
                                "summary": "Preview Mode Nexus metadata lookup result.",
                                "version": "1.2.0",
                                "author": "CommunityAuthor",
                                "updated_time": "",
                                "endorsement_count": 120,
                                "mod_url": f"https://www.nexusmods.com/{domain}/mods/{mod_id}",
                            },
                        },
                    )
                    return
                mod_info = fetch_nexus_mod_info(domain, mod_id, api_key)
                self._send_json(HTTPStatus.OK, {"ok": True, "mod": mod_info})
                return

            if self.state.demo_mode and self.state.transport_override is None:
                self._handle_demo_get(path, query)
                return

            transport = self.state.make_transport()
            data_root = self.state.config.data_root

            if path == "/api/storage/games":
                self._send_operational_json(
                    list_installed_games(transport, preferred_data_root=data_root)
                )
                return

            if path == "/api/transfer/roots":
                self._send_operational_json(
                    list_transfer_roots(transport, preferred_data_root=data_root)
                )
                return

            if path == "/api/transfer/list":
                root_id = (query.get("root_id", ["inbox"])[0] or "inbox").strip()
                rel_path = (query.get("rel_path", [""])[0] or "").strip()
                self._send_operational_json(
                    list_remote_directory(
                        transport,
                        root_id=root_id,
                        rel_path=rel_path,
                        preferred_data_root=data_root,
                    )
                )
                return

            if path == "/api/saves/snapshots":
                listing = list_save_snapshots(transport, preferred_data_root=data_root)
                copy_cfg = self.state.config_snapshot()
                if listing.get("ok") and copy_cfg.resolved_mode() != "local_handheld":
                    listing["copies"] = {
                        **copies_on_this_computer(listing, cfg=copy_cfg), "always": copy_cfg.copy_saves_here,
                    }
                self._send_operational_json(listing)
                return

            if path == "/api/saves/auto":
                self._send_json(HTTPStatus.OK, self.state.auto_backups.status(fresh="fresh" in query))
                return

            if path == "/api/playtime":
                self._send_json(HTTPStatus.OK, self.state.playtime.status(query))
                return

            if path == "/api/saves/list":
                known = load_scan(self.state.config_snapshot())
                scan = for_display(known["scan"], known["skip"]) if known["scan"] else None
                self._send_json(HTTPStatus.OK, {"ok": True, "scan": scan})
                return

            if path == "/api/saves/cloud-check":
                self._send_operational_json(
                    check_cloud_save_sync_health(transport, preferred_data_root=data_root)
                )
                return

            if path == "/api/mods/games":
                self._send_operational_json(
                    discover_moddable_games(
                        transport,
                        user_excluded=self.state.config.excluded_games,
                        preferred_data_root=data_root,
                        custom_targets=self.state.config.custom_mod_targets,
                    )
                )
                return

            if path == "/api/mods/installed":
                install_dir = (query.get("install_dir", [""])[0] or "").strip()
                adapter = (query.get("adapter", ["generic"])[0] or "generic").strip()
                if not install_dir:
                    self._send_json(HTTPStatus.OK, {"mod_dir": "", "exists": False, "mods": []})
                    return
                self._send_operational_json(
                    list_installed_mods(transport, install_dir=install_dir, adapter=adapter, loader=loader_files(
                        query.get("game", [""])[0], query.get("steam", [""])[0]
                    ) if normalize_mod_adapter(adapter) == "generic" else None)
                )
                return

            if path == "/api/mods/profiles":
                game_id = (query.get("game_id", [""])[0] or "").strip()
                game_name = (query.get("game_name", [""])[0] or "").strip()
                self._send_operational_json(
                    list_mod_profiles(
                        transport,
                        game_id=game_id,
                        game_name=game_name,
                        preferred_data_root=data_root,
                    )
                )
                return

            if path == "/api/mods/backups":
                self._send_operational_json(
                    list_mod_backups(transport, preferred_data_root=data_root)
                )
                return

            if path == "/api/streaming/status":
                self._send_operational_json(
                    inspect_streaming_and_emulation(transport, preferred_data_root=data_root)
                )
                return

            if path == "/api/emulation/library":
                library = list_rom_library(transport, preferred_data_root=data_root)
                self.state.rom_root = library["root"]
                # Each game is held on this computer while it is sent, so the page can warn before starting.
                library["computer_free_bytes"] = int(shutil.disk_usage(self.state.get_staging_root()).free)
                self._send_operational_json(library)
                return

            if path == "/api/emudeck/audit":
                self._send_operational_json(
                    audit_emudeck(transport, preferred_data_root=data_root)
                )
                return

            if path == "/api/controller/status":
                inspected = inspect_controller_profiles(transport, preferred_data_root=data_root)
                if inspected.get("ok") is False:
                    self._send_operational_json({**inspected, "archives": []})
                    return
                backups = list_controller_profile_backups(transport, preferred_data_root=data_root)
                if backups.get("ok") is False:
                    self._send_operational_json({**inspected, "ok": False, "error": backups.get("error"), "archives": []})
                    return
                self._send_operational_json(
                    {**inspected, "archives": backups.get("archives", [])}
                )
                return

            if path == "/api/capabilities":
                probe_cap = transport.probe()
                if probe_cap.get("ok"):
                    caps = inspect_capabilities(transport, self.state.config_snapshot())
                else:
                    cached_snap = self._last_known_overview()
                    caps = inspect_capabilities(None, self.state.config_snapshot(), snapshot=cached_snap)
                self._send_json(HTTPStatus.OK, caps)
                return

            if path == "/api/battery":
                self._send_operational_json(get_battery_and_sleep_diagnostics(transport))
                return

            if path == "/api/computers":
                cfg = self.state.config_snapshot()
                self._send_json(HTTPStatus.OK, {**list_computers(transport, ssh_key=cfg.ssh_key), "device": _which_handheld(cfg)})
                return

            if path == "/api/startup":
                self._send_operational_json(list_user_startup_apps(transport))
                return

            if path == "/api/rescue/processes":
                self._send_operational_json(list_closable_games_and_launchers(transport))
                return

            if path == "/api/media":
                raw_lim = (query.get("limit", ["60"])[0] or "60").strip()
                try:
                    eff_lim = max(1, min(1000, int(raw_lim)))
                except ValueError:
                    eff_lim = 60
                kind = (query.get("kind", ["all"])[0] or "all").strip()
                self._send_operational_json(
                    list_handheld_media(
                        transport,
                        limit=eff_lim,
                        kind=kind,
                        include_remote_paths=False,
                    )
                )
                return

            if path == "/api/covers":
                known = self._last_known_overview()
                games = [g for g in known.get("all_games") or known.get("games") or [] if isinstance(g, dict)]
                steam_path = str((known.get("environment") or {}).get("steam_path") or "")
                self._send_json(HTTPStatus.OK, game_covers(transport, games, steam_path, config_dir() / "covers"))
                return

            if path == "/api/storage/facts":
                self._send_json(HTTPStatus.OK, self._game_facts(transport, data_root))
                return

            if path == "/api/emulation/covers":
                # The page has just shown the list, so its folder is known.
                root = self.state.rom_root
                found = rom_covers(transport, query.get("game", []), root, config_dir() / "covers") if root else {"covers": {}, "complete": False}
                self._send_json(HTTPStatus.OK, found)
                return

            if path == "/api/media/previews":
                ids = [part for part in query.get("ids", [""])[0].split(",") if part]
                self._send_operational_json({"previews": read_media_previews(transport, ids)})
                return

            if path == "/api/media/thumbnail":
                media_ref = (query.get("id", query.get("path", [""]))[0] or "").strip()
                img_bytes, mime_type = read_media_thumbnail_bytes(
                    transport,
                    remote_path=media_ref,
                    **({"max_bytes": FULL_IMAGE_MAX_BYTES, "timeout": 90} if query.get("size") == ["full"] else {}),
                )
                self._send_binary(
                    HTTPStatus.OK,
                    img_bytes,
                    content_type=mime_type,
                    cache_control="private, max-age=300",
                )
                return

            if path == "/api/travel":
                self._send_operational_json(run_travel_readiness_check(transport, self.state.config_snapshot()))
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint."})
        except FileNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except _PLAIN_ERRORS as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": plain_error(exc)})

    def _handle_guide_post(self, path: str, body: dict[str, Any]) -> None:
        state = self.state
        demo = state.demo_mode and state.transport_override is None
        game, steam, store = (str(body.get(k) or "") for k in ("game", "steam", "store"))
        out: dict[str, Any] = {"ok": True, "preview": demo}
        try:
            if path == "/api/mods/guide-save":
                if demo:
                    own_guides.check(body.get("guide"))
                else:
                    own_guides.save(body.get("guide"))
            elif path == "/api/mods/guide-remove":
                out["removed"] = not demo and own_guides.remove(game, steam)
            elif path == "/api/mods/guide-share":
                out.update(own_guides.share(body.get("guide"), rules_for(game, steam, own=False)))
            elif path == "/api/mods/guide-switch":
                out["enabled"] = body.get("on") is True
                if not demo:
                    with state.edit_config() as cfg:
                        cfg.guide_fetch_enabled = out["enabled"]
                        save_config(cfg)
            elif path == "/api/mods/guide-fetch":
                out.update({"new": 0, "all": 0, "refused": 0} if demo else own_guides.fetch())
            else:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint."})
                return
        except GuideError as exc:
            self._send_json(HTTPStatus.OK, {"ok": False, "problems": exc.problems})
            return
        if game:
            out["mod_rules"] = describe(game, steam, store)
        state.invalidate_cache()  # the list of games says which ones have a guide
        self._send_json(HTTPStatus.OK, out)

    def _handle_update_post(self, path: str, body: dict[str, Any]) -> None:
        state = self.state
        demo = state.demo_mode and state.transport_override is None
        if path == "/api/updates/check":
            if demo:
                state.demo_update_found = True
            else:
                updates.check_now()
            self._send_json(HTTPStatus.OK, state.update_status())
        elif path == "/api/updates/switch":
            on = body.get("on") is True
            if not demo:
                with state.edit_config() as cfg:
                    cfg.update_check_enabled = on
                    save_config(cfg)
            self._send_json(HTTPStatus.OK, {"ok": True, "check_enabled": on})
        elif path == "/api/updates/seen":
            if not demo:
                updates.forget_result()
            self._send_json(HTTPStatus.OK, {"ok": True})
        elif path == "/api/updates/earlier":
            install = updates.find_install()
            versions = demo_earlier_versions(__version__) if demo else updates.earlier_versions(install)
            self._send_json(HTTPStatus.OK, {
                "ok": True, "version": __version__, "versions": versions, "oldest": updates.oldest_to_go_back_to(),
                "can_update": demo or not install.problem, "problem": "" if demo else install.problem,
            })
        elif path in ("/api/updates/install", "/api/updates/go-back"):
            wanted, back = str(body.get("version") or ""), path == "/api/updates/go-back"
            work = _pretend_update if demo else lambda rep: install_update(state, wanted, rep, back=back)
            # It waits for other tasks by itself, so the download can run beside them.
            job = state.job_manager.submit("app.update", work, needs_lock=False)
            self._send_json(HTTPStatus.OK, {"ok": True, "async": True, "job": job.to_dict()})
        else:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found."})

    def _handle_pin_pair_step(self, step: str, pairing_id: str) -> None:
        session = self.state._pin_pairing
        if session is None or not secrets.compare_digest(session.pairing_id.encode(), pairing_id.encode()):
            raise SafetyViolationError("This pairing request is no longer active. Start again.")
        if step == "cancel":
            self.state._pin_pairing = None
            session.pending.cancel()
            self._send_json(HTTPStatus.OK, {"ok": True, "status": "cancelled"})
            return
        if step == "confirm":
            session.confirmed = True
        with session.guard:
            if session.outcome is None:
                try:
                    status = session.done or session.pending.poll()
                except PairingConnectionError:
                    # Setup on the handheld can briefly drop the network; the page keeps polling.
                    status = {"status": "reconnecting"}
                except SafetyViolationError:
                    self.state._pin_pairing = None
                    raise
                if status.get("status") == "done":
                    session.done = status
                if session.done is None or not session.confirmed:
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "status": str(status.get("status") or ""), "confirmed": session.confirmed},
                    )
                    return
                self.state.set_preview(False)  # first, so that the pairing goes into the real settings
                session.outcome = self.state.update_config(
                    lambda cfg: finish_pin_pairing(cfg, session.pending, status)
                )
                if status.get("program") is True:
                    updates.note_handheld_without_python()
                self.state.invalidate_cache()
        self._send_json(HTTPStatus.OK, {**session.outcome, "status": "paired"})

    def _handle_demo_get(self, path: str, query: dict[str, list[str]]) -> None:
        snap = _demo_snapshot()
        if path == "/api/storage/games":
            self._send_json(
                HTTPStatus.OK,
                {
                    "volumes": snap["environment"]["volumes"],
                    "steam_libraries": snap["environment"]["steam_libraries"],
                    "games": snap["games"],
                },
            )
            return
        if path == "/api/transfer/roots":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "backup_root": "D:\\AllyCompanion",
                    "roots": [
                        {"id": "inbox", "label": "Companion Inbox", "path": "D:\\AllyCompanion\\Inbox", "writable": True},
                        {"id": "downloads", "label": "Downloads", "path": "C:\\Users\\Player\\Downloads", "writable": True},
                        {"id": "screenshots", "label": "Screenshots", "path": "C:\\Users\\Player\\Pictures\\Screenshots", "writable": True},
                        {"id": "emulation_roms", "label": "Emulation ROMs", "path": "D:\\Emulation\\roms", "writable": True},
                        {"id": "save_backups", "label": "Save Backups (Read-Only)", "path": "D:\\AllyCompanion\\Saves", "writable": False},
                    ],
                },
            )
            return
        if path == "/api/transfer/list":
            root_id = (query.get("root_id", ["inbox"])[0] or "inbox").strip()
            demo_dir = self.state.get_staging_root() / "demo_transfers" / validate_single_folder_name(root_id, "root_id")
            entries = []
            if demo_dir.is_dir():
                for child in sorted(demo_dir.iterdir()):
                    if child.is_file():
                        entries.append({
                            "name": child.name,
                            "rel_path": child.name,
                            "is_dir": False,
                            "size_bytes": int(child.stat().st_size),
                        })
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "root_id": root_id, "writable": root_id != "save_backups", "entries": entries},
            )
            return
        if path == "/api/saves/snapshots":
            last = self.state.demo_backups
            made = max(b["at"] for b in last.values())
            older = self.state.demo_old_backups
            snapshot = {
                "snapshot_id": "ludusavi_latest",
                "kind": "ludusavi",
                "created_at": datetime.fromtimestamp(made).astimezone().isoformat(timespec="seconds"),
                "size_bytes": 9 * 1024**2 * len(last),
                "game_count": len(last),
                "file_count": 7 * len(last),
                "games": sorted(last),
            }
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True, "backup_dir": "D:\\AllyCompanion\\Saves", "snapshots": [snapshot, *older], "last_backups": last,
                    "copies": {
                        "state": self.state.demo_copy_state(), "only_here": 0, "always": self.state.config.copy_saves_here,
                        "folder": "",
                    },
                },
            )
            return
        if path == "/api/saves/auto":
            self._send_json(HTTPStatus.OK, self.state.auto_backups.status())
            return
        if path == "/api/playtime":
            self._send_json(HTTPStatus.OK, self.state.playtime.status(query))
            return
        if path == "/api/saves/list":
            self._send_json(HTTPStatus.OK, {"ok": True, "scan": for_display(demo_save_scan(), self.state.demo_skipped_saves)})
            return
        if path == "/api/saves/cloud-check":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "read_only": True,
                    "steam_cloud": {"remotecache_files_scanned": 2, "pending_count": 0, "all_synced": True},
                    "xbox_cloud": {"gaming_services_state": "Running", "gaming_services_running": True},
                    "advisories": [],
                },
            )
            return
        if path == "/api/mods/games":
            self._send_json(HTTPStatus.OK, {"active": snap["games"], "excluded": snap["excluded"], "total_scanned": 4})
            return
        if path == "/api/mods/installed":
            adapter = (query.get("adapter", ["smapi"])[0] or "smapi").strip()
            mods = self.state.demo_mods.get(adapter, [])
            self._send_json(
                HTTPStatus.OK,
                {
                    "mod_dir": demo_mod_dir(query.get("install_dir", [""])[0] or "C:\\Steam\\steamapps\\common\\Stardew Valley"),
                    "exists": bool(mods) or adapter != "generic",
                    "mods": mods,
                },
            )
            return
        if path == "/api/mods/profiles":
            game_id = (query.get("game_id", [""])[0] or "").strip()
            self._send_json(HTTPStatus.OK, {"ok": True, "profiles": demo_mod_profiles(game_id)})
            return
        if path == "/api/mods/backups":
            self._send_json(HTTPStatus.OK, {"ok": True, "backups": demo_mod_backups()})
            return
        if path == "/api/streaming/status":
            self._send_json(HTTPStatus.OK, snap["streaming"])
            return
        if path == "/api/emulation/library":
            self._send_json(HTTPStatus.OK, demo_rom_library(self.state.demo_roms))
            return
        if path == "/api/emudeck/audit":
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "total_roms": 42, "gamelists_checked": 4, "valid_gamelists": 4, "syncthing_conflicts": [], "warnings": []},
            )
            return
        if path == "/api/controller/status":
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "oem_suites": {"armoury_crate_se": True}, "total_files": 3, "total_bytes": 4096, "archives": []},
            )
            return
        if path == "/api/capabilities":
            caps = inspect_capabilities(None, self._effective_capabilities_config(), snapshot=snap)
            self._send_json(HTTPStatus.OK, caps)
            return
        if path == "/api/battery":
            self._send_json(HTTPStatus.OK, demo_battery(82, time.strftime("%Y-%m-%dT%H:%M:%S%z")))
            return
        if path == "/api/computers":
            self._send_json(HTTPStatus.OK, {"ok": True, "at": time.time(), "computers": self.state.demo_computers})
            return
        if path == "/api/startup":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "collected_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                    "apps": [
                        {
                            "name": "EpicGamesLauncher",
                            "display_name": "Epic Games Launcher",
                            "command": '"C:\\Program Files (x86)\\Epic Games\\Launcher\\Engine\\Binaries\\Win64\\EpicGamesLauncher.exe" -silent',
                            "enabled": False,
                            "protected": False,
                            "recommended_trim": True,
                            "description": "Game store launcher background auto-start.",
                            "note": "Still launches normally when opening an Epic game.",
                            "approved_present": True,
                            "approved_hex": "030000000000000000000000",
                            "disabled_at": None,
                        }
                    ],
                    "has_backup": True,
                    "backup_path": "C:\\Users\\Player\\AppData\\Roaming\\AllyCompanion\\startup_approved_backup.json",
                    "counts": {"total": 1, "enabled": 0, "disabled": 1, "recommended_trim_enabled": 0, "protected": 0},
                },
            )
            return
        if path == "/api/rescue/processes":
            self._send_json(HTTPStatus.OK, demo_processes(time.strftime("%Y-%m-%dT%H:%M:%S%z")))
            return
        if path == "/api/media":
            kind = (query.get("kind", ["all"])[0] or "all").strip().lower()
            demo_items = demo_captures()
            if kind in ("screenshot", "clip"):
                demo_items = [it for it in demo_items if it["kind"] == kind]
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "kind": kind if kind in ("all", "screenshot", "clip") else "all",
                    "limit": 60,
                    "total_count": len(demo_items),
                    "total_bytes": sum(it["size_bytes"] for it in demo_items),
                    "screenshot_count": sum(1 for it in demo_items if it["kind"] == "screenshot"),
                    "clip_count": sum(1 for it in demo_items if it["kind"] == "clip"),
                    "by_source": {
                        src: {
                            "count": sum(1 for it in demo_items if it["source"] == src),
                            "bytes": sum(it["size_bytes"] for it in demo_items if it["source"] == src),
                        }
                        for src in sorted({it["source"] for it in demo_items})
                    },
                    "sources": [{"source": "steam", "label": "Steam — Stardew Valley", "game_name": "Stardew Valley", "appid": "413150"}],
                    "items": demo_items,
                },
            )
            return
        if path == "/api/storage/facts":
            facts = game_facts(snap["all_games"], steam=demo_steam_times(), scan=demo_save_scan(), backups=self.state.demo_backups,
                               totals=self.state.playnite.totals(self.state.config),
                               sessions=self.state.playnite.sessions(self.state.config, self.state.playtime._demo_state()["sessions"]),
                               tracked=self.state.playtime._demo_state()["tracked"])
            self._send_json(HTTPStatus.OK, {"ok": True, **facts})
            return
        if path == "/api/covers":
            self._send_json(HTTPStatus.OK, {"covers": demo_covers(), "complete": True})
            return
        if path == "/api/emulation/covers":
            self._send_json(HTTPStatus.OK, {"covers": demo_rom_covers(self.state.demo_roms), "complete": True})
            return
        if path == "/api/media/previews":
            self._send_json(HTTPStatus.OK, {"previews": {}})  # the page then asks for each sample picture
            return
        if path == "/api/media/thumbnail":
            media_ref = (query.get("id", query.get("path", [""]))[0] or "").strip()
            if not media_ref or ".." in media_ref or "\x00" in media_ref:
                raise SafetyViolationError("Invalid media identifier.")
            if media_ref.lower().endswith(".png"):
                media_ref = "med_0123456789abcdef0123"
            self._send_binary(
                HTTPStatus.OK,
                demo_capture_png(media_ref),
                content_type="image/png",
                cache_control="private, max-age=300",
            )
            return
        if path == "/api/travel":
            self._send_json(HTTPStatus.OK, demo_travel(82, snap["environment"]["volumes"]))
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown endpoint."})

    def _receive_then_submit(
        self,
        name: str,
        *,
        max_bytes: int,
        job_type: str,
        slot_prefix: str,
        work: Callable[[Path, ProgressReporter], dict[str, Any]],
        expected_sha: str = "",
    ) -> None:
        """Receive a file from the browser, then hand it to a background job. The temporary copy is always removed."""
        size = int((self.headers.get("Content-Length") or "0").strip() or 0)
        staging = self.state.get_staging_root()
        if shutil.disk_usage(staging).free < size + 1024**3:
            raise SafetyViolationError(
                "This computer does not have enough free space. It keeps a temporary copy while sending the file."
            )
        slot = staging / f"{slot_prefix}_{secrets.token_hex(8)}"
        slot.mkdir(parents=True)
        staged = slot / name

        def _cleanup() -> None:
            staged.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                slot.rmdir()

        def _worker(rep: ProgressReporter) -> dict[str, Any]:
            try:
                return work(staged, rep)
            finally:
                _cleanup()

        try:
            _, digest = self._stream_body_to_file(staged, max_bytes=max_bytes)
            if expected_sha and expected_sha != digest:
                raise SafetyViolationError("The file changed on its way to this computer. Send it again.")
            job = self.state.job_manager.submit(job_type, _worker)
        except Exception:
            _cleanup()
            raise
        self._send_json(HTTPStatus.OK, {"ok": True, "async": True, "job": job.to_dict()})

    def _handle_streamed_transfer_upload(self) -> None:
        raw_name = urllib.parse.unquote((self.headers.get("X-File-Name") or "").strip())
        safe_filename = validate_single_folder_name(raw_name, "upload filename")
        root_id = (self.headers.get("X-Root-Id") or "inbox").strip()
        rel_dir = urllib.parse.unquote((self.headers.get("X-Rel-Dir") or "").strip())
        overwrite = (self.headers.get("X-Overwrite") or "0").strip().lower() in ("1", "true", "yes")
        expected_sha = (self.headers.get("X-Expected-Sha256") or "").strip().lower()

        def _send(staged: Path, rep: ProgressReporter | None = None) -> dict[str, Any]:
            if rep is not None:
                rep.update(message=f"Sending {safe_filename}")
            if self.state.demo_mode and self.state.transport_override is None:
                result = self._demo_send_file(staged, root_id, overwrite, rep)
            else:
                result = send_file_to_handheld(
                    self.state.make_transport(),
                    local_path=staged,
                    root_id=root_id,
                    rel_dir=rel_dir,
                    overwrite=overwrite,
                    preferred_data_root=self.state.config.data_root,
                    progress=rep,
                )
            if rep is not None:
                rep.update(message=f"Sent {safe_filename}. The copy was checked.")
            return result

        if (self.headers.get("X-Background") or "").strip() == "1":
            # Say that something else is running before the browser hands over a large file, not after.
            with self.state.lock_manager.acquire("transfer.send", holder="desktop_web"):
                pass
            self._receive_then_submit(
                safe_filename,
                max_bytes=self.state.max_upload_bytes,
                job_type="transfer.send",
                slot_prefix="up",
                work=_send,
                expected_sha=expected_sha,
            )
            return

        with self.state.lock_manager.acquire("transfers.upload_complete", holder="desktop_web"):
            upload_slot = self.state.get_staging_root() / f"up_{secrets.token_hex(8)}"
            upload_slot.mkdir(parents=True, exist_ok=True)
            staged_file = upload_slot / safe_filename
            try:
                _, digest = self._stream_body_to_file(
                    staged_file,
                    max_bytes=self.state.max_upload_bytes,
                )
                if expected_sha and expected_sha != digest:
                    raise SafetyViolationError("The file did not arrive complete. Try again.")
                self._send_json(HTTPStatus.OK, _send(staged_file))
            finally:
                staged_file.unlink(missing_ok=True)
                try:
                    upload_slot.rmdir()
                except OSError:
                    pass

    def _this_handheld(self) -> tuple[CompanionConfig, Any]:
        """Settings and connection that belong together, for a job during which another handheld can be chosen."""
        with self.state._config_lock:
            return self.state.config_snapshot(), self.state.make_transport()

    def _import_from_playnite(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        importer, name = self.state.playnite, str(body.get("name") or "")
        if path == "/api/playnite/start":
            return importer.start()
        if path == "/api/playnite/look":
            demo = self.state.demo_mode and self.state.transport_override is None
            known = _demo_snapshot() if demo else self._last_known_overview()
            return importer.look(name, body.get("answers"), [g for g in known.get("all_games") or known.get("games") or [] if isinstance(g, dict)])
        if path == "/api/playnite/add":
            return importer.add(name, body.get("choices"))
        if path == "/api/playnite/leave":
            return importer.leave(name)
        if path == "/api/playnite/undo":
            return importer.undo(str(body.get("id") or ""))
        raise SafetyViolationError("The app does not know this request.")

    def _change_auto_backups(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        auto = self.state.auto_backups
        if path == "/api/saves/auto":
            return auto.change(body)
        if path == "/api/saves/auto/run":
            games = body.get("games")
            if games is not None and not (isinstance(games, list) and games and all(isinstance(g, str) and g for g in games)):
                raise SafetyViolationError("The list of games is not valid.")
            return {"ok": True, "async": True, "job": auto.run(games)}
        if path == "/api/saves/auto/skip":
            return auto.skip_game(str(body.get("game") or ""))
        if path == "/api/saves/auto/mods":
            return auto.mods_then_and_now(str(body.get("snapshot_id") or ""))
        if path == "/api/saves/auto/keep" and isinstance(body.get("forever"), bool):
            auto.keep(str(body.get("snapshot_id") or ""), body["forever"])
            return {"ok": True}
        raise SafetyViolationError("The app does not know this task for automatic backups.")

    def _not_backed_up(self, body: dict[str, Any], transport: HandheldTransport, data_root: str) -> bool:
        """Back up the game's saves before its mods change, if that is on. When that fails, the page asks what to do."""
        failed = self.state.auto_backups.before_mods(body, transport, data_root)
        if failed:
            self._send_json(HTTPStatus.CONFLICT, failed)
        return failed is not None

    def _start_save_copy(self, direction: str) -> None:
        """Copy the backups that are missing on this computer, or on the handheld, in the background."""
        if direction not in ("to_computer", "to_handheld"):
            raise SafetyViolationError("Choose where the backups should be copied to.")
        is_demo = self.state.demo_mode and self.state.transport_override is None
        copy_cfg, copy_from = self._this_handheld()

        def _worker(rep: ProgressReporter) -> dict[str, Any]:
            try:
                if is_demo:
                    for step in range(1, 11):
                        rep.raise_if_cancelled()
                        rep.update(message="Copying 3 save backups", bytes_done=step * 2**20, bytes_total=10 * 2**20)
                        time.sleep(0.2)
                    self.state.demo_copy_backups()
                    saves: dict[str, Any] = {"downloaded": ["Hades", "Stardew Valley", "Emulator saves"], "uploaded": []}
                else:
                    saves = sync_save_snapshots(copy_from, cfg=copy_cfg, progress=rep, direction=direction)
            except JobCancelledError:
                raise JobCancelledError("Stopped. Save backups that were already copied are kept.") from None
            copied = len(saves["downloaded"]) + len(saves["uploaded"])
            place = "this computer" if direction == "to_computer" else "the handheld"
            said = f"{'1 save backup' if copied == 1 else f'{copied} save backups'} copied to {place}."
            if not copied:
                said = f"All your save backups were already on {place}."
            if left := _not_copied(saves):
                said = f"{said if copied else 'Nothing was copied.'} {left}"
            rep.update(message=said)
            return {"ok": True, **{k: saves.get(k, []) for k in ("downloaded", "uploaded", "conflicts", "warnings")}}

        self._start_job("sync.copy_saves", _worker)

    def _start_save_sync(self) -> None:
        """Match the settings, then copy save backups both ways, in the background."""
        is_demo = self.state.demo_mode and self.state.transport_override is None

        def _worker(rep: ProgressReporter) -> dict[str, Any]:
            rep.update(message="Matching your settings")
            try:
                if is_demo:
                    for step in range(1, 21):
                        rep.raise_if_cancelled()
                        rep.update(message="Copying 3 save backups", bytes_done=step * 2**20, bytes_total=20 * 2**20)
                        time.sleep(0.2)
                    saves: dict[str, Any] = {"downloaded": ["Hades", "Celeste", "Balatro"], "uploaded": []}
                    settings: dict[str, Any] = {}
                else:
                    transport = self.state.make_transport()
                    with self.state._sync_lock:
                        settings = self.state.update_config(
                            lambda cfg: run_full_companion_sync(transport, cfg=cfg, include_saves=False)
                        )
                    # Outside that lock: this part can take minutes, and settings may be matched again meanwhile.
                    saves = sync_save_snapshots(
                        transport, cfg=self.state.config_snapshot(), device_key=settings["device_key"], progress=rep
                    )
            except JobCancelledError:
                raise JobCancelledError("Stopped. Save backups that were already copied are kept.") from None
            finally:
                self.state.invalidate_cache()
            here, there = len(saves["downloaded"]), len(saves["uploaded"])
            copied = [f"{here} to this computer" if here else "", f"{there} to the handheld" if there else ""]
            rep.update(
                message="Your settings now match on this computer and the handheld. "
                + (f"Save backups copied: {' and '.join(filter(None, copied))}." if here or there else "No save backups needed copying.")
            )
            shown = ("downloaded", "uploaded", "conflicts", "unsupported_items", "warnings")
            quarantined = (settings.get("preferences") or {}).get("remote_config_quarantined")
            return {"ok": True, **{key: saves.get(key, []) for key in shown}, "remote_config_quarantined": quarantined}

        self._start_job("sync.mirror_saves", _worker)

    def _start_transfer_fetch(self, body: dict[str, Any]) -> None:
        """Copy a file from the handheld to this computer in the background. The browser saves it afterwards."""
        root_id, rel_path = str(body.get("root_id") or "").strip(), str(body.get("rel_path") or "").strip()
        name = PureWindowsPath(rel_path).name or "download.bin"
        is_demo = self.state.demo_mode and self.state.transport_override is None
        staging = self.state.get_staging_root()

        def _worker(rep: ProgressReporter) -> dict[str, Any]:
            slot = staging / f"dl_{secrets.token_hex(8)}"
            slot.mkdir(parents=True)
            has_room = False

            def _on_bytes(done: int, total: int) -> None:
                nonlocal has_room
                rep.raise_if_cancelled()
                if not has_room and shutil.disk_usage(staging).free < 2 * total + 1024**3:
                    raise SafetyViolationError(
                        f"This computer does not have enough free space for {name}. It needs room for the file twice, "
                        "because it makes a temporary copy first."
                    )
                has_room = True
                rep.update(bytes_done=done, bytes_total=total)

            _on_bytes.is_cancelled = rep.is_cancelled  # type: ignore[attr-defined]  # ends a transfer that has stalled
            rep.update(message=f"Downloading {name}")
            try:
                if is_demo:
                    local, sha = self._demo_fetch_file(slot, root_id, name, _on_bytes)
                else:
                    got = pull_file_from_handheld(
                        self.state.make_transport(),
                        root_id=root_id,
                        rel_path=rel_path,
                        local_dest=slot,
                        preferred_data_root=self.state.config.data_root,
                        progress=_on_bytes,
                    )
                    local, sha = Path(got["local_path"]), str(got["sha256"])
                rep.raise_if_cancelled()
                size = local.stat().st_size
                return {"ticket": self.state.keep_fetched_file(local, sha), "name": name, "bytes": size, "sha256": sha}
            except BaseException:
                shutil.rmtree(slot, ignore_errors=True)
                raise

        self._start_job("transfer.fetch", _worker, needs_lock=False)

    def _send_fetched_file(self, ticket: str) -> None:
        """Hand over a file once. A link cannot carry the page's token, so this checks the session cookie instead."""
        if not self._has_session_cookie():
            self._send_html(HTTPStatus.FORBIDDEN, _LOCKED_PAGE)
            return
        kept = self.state.take_fetched_file(ticket)
        if kept is None:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "This file is no longer here. Choose Download again."})
            return
        try:
            self._send_file(kept[0], filename=kept[0].name, extra_headers={"X-SHA256": kept[1]})
        finally:
            shutil.rmtree(kept[0].parent, ignore_errors=True)

    def _demo_fetch_file(
        self, slot: Path, root_id: str, name: str, on_bytes: Callable[[int, int], None]
    ) -> tuple[Path, str]:
        source = self.state.get_staging_root() / "demo_transfers" / validate_single_folder_name(root_id, "root_id")
        source /= validate_single_folder_name(name, "filename")
        if not source.is_file():
            raise FileNotFoundError(f"{name} is not in that folder.")
        size = source.stat().st_size
        for step in range(1, 21):
            on_bytes(size * step // 20, size)
            time.sleep(0.2)
        local = slot / name
        shutil.copyfile(source, local)
        return local, sha256_file(local)

    def _demo_send_file(
        self, staged: Path, root_id: str, overwrite: bool, rep: ProgressReporter | None
    ) -> dict[str, Any]:
        """Preview Mode: keep the file on this computer, as if it had been sent."""
        if root_id == "save_backups":
            raise SafetyViolationError("Transfer root 'save_backups' is read-only.")
        safe_root = validate_single_folder_name(root_id, "root_id")
        dest_dir = self.state.get_staging_root() / "demo_transfers" / safe_root
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / staged.name
        if dest.exists() and not overwrite:
            raise SafetyViolationError(
                f"'{staged.name}' already exists in that folder on the handheld. Choose to replace it, or rename your file."
            )
        size = staged.stat().st_size
        if rep is not None:
            for step in range(1, 21):
                rep.raise_if_cancelled()
                rep.update(bytes_done=size * step // 20, bytes_total=size)
                time.sleep(0.2)
        shutil.copyfile(staged, dest)
        return {
            "ok": True,
            "root_id": safe_root,
            "remote_path": f"D:\\AllyCompanion\\{safe_root}\\{staged.name}",
            "bytes": size,
            "sha256": sha256_file(dest),
        }

    def _handle_rom_upload(self) -> None:
        """Receive one game from the browser, then copy it to the handheld in a background job."""
        name = validate_single_folder_name(
            urllib.parse.unquote((self.headers.get("X-File-Name") or "").strip()), "game filename"
        )
        system = validate_single_folder_name((self.headers.get("X-System") or "").strip(), "console folder")
        demo = self.state.demo_mode and self.state.transport_override is None

        def _add(staged: Path, rep: ProgressReporter) -> dict[str, Any]:
            if demo:
                size = staged.stat().st_size
                for step in range(1, 6):
                    rep.raise_if_cancelled()
                    rep.update(bytes_done=size * step // 5, bytes_total=size)
                    time.sleep(0.1)
                self.state.demo_roms.append({"system": system, "file": name, "bytes": size, "modified": int(time.time())})
                return {"ok": True, "preview": True}
            return add_rom(
                self.state.make_transport(),
                local_path=staged,
                system=system,
                preferred_data_root=self.state.config.data_root,
                progress=rep,
            )

        if demo and system != "bios":
            library = demo_rom_library(self.state.demo_roms)
            info = next((s for s in library["systems"] if s["id"] == system), None)
            if info is None:
                raise SafetyViolationError(f"There is no '{system}' console folder on the handheld.")
            check_file_type(info["name"], name, info["extensions"])
        self._receive_then_submit(
            name, max_bytes=MAX_ROM_BYTES, job_type="emulation.add_game", slot_prefix="rom", work=_add
        )

    def _handle_streamed_mod_stage(self) -> None:
        raw_name = urllib.parse.unquote((self.headers.get("X-File-Name") or "").strip())
        safe_filename = validate_single_folder_name(raw_name, "mod archive filename")
        game_id = urllib.parse.unquote((self.headers.get("X-Game-Id") or "").strip())
        game_name = urllib.parse.unquote((self.headers.get("X-Game-Name") or "Game").strip())
        install_dir = urllib.parse.unquote((self.headers.get("X-Install-Dir") or "").strip())
        adapter = urllib.parse.unquote((self.headers.get("X-Adapter") or "generic").strip())

        stage_id = secrets.token_hex(8)
        stage_slot = self.state.get_staging_root() / f"modstage_{stage_id}"
        stage_slot.mkdir(parents=True, exist_ok=True)
        archive_file = stage_slot / safe_filename

        game = {"game_id": game_id, "game_name": game_name, "install_dir": install_dir, "adapter": adapter}
        try:
            self._stream_body_to_file(archive_file, max_bytes=DEFAULT_MOD_ARCHIVE_MAX_BYTES)
            if self._handheld_or_preview() is None and normalize_mod_adapter(adapter) != "generic":
                summary = inspect_mod_archive(archive_file)
                fomod = (
                    parse_fomod_xml(read_fomod_xml_from_archive(archive_file))
                    if summary.get("has_fomod")
                    else None
                )
                base_game_dir = install_dir or r"C:\Games"
                self.state.register_staged_mod(stage_id, archive_file)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "stage_id": stage_id,
                        "dry_run": True,
                        "archive": safe_filename,
                        "mod_name": archive_file.stem,
                        "target_mod_dir": demo_mod_dir(base_game_dir),
                        "has_fomod": bool(summary["has_fomod"]),
                        "fomod": fomod,
                        "file_count": summary["file_count"],
                        "total_bytes": summary["total_bytes"],
                        "warning": missing_mod_note(summary["members"], adapter),
                    },
                )
                return

            self._send_json(HTTPStatus.OK, self._check_staged_mod(stage_id, archive_file, game))
        except Exception:
            archive_file.unlink(missing_ok=True)
            try:
                stage_slot.rmdir()
            except OSError:
                pass
            raise

    def _check_staged_mod(self, stage_id: str, archive_file: Path, game: dict[str, str]) -> dict[str, Any]:
        """Work out what installing this file would do, and keep the file ready for the person's answer."""
        if normalize_mod_adapter(game["adapter"]) == "generic":  # no rules for this game: the person chooses the folder
            preview = choose_place(
                self._handheld_or_preview(), archive_file,
                game_id=game["game_id"], game_name=game["game_name"], install_dir=game["install_dir"],
            )
            self.state.register_staged_mod(stage_id, archive_file)
            return {"ok": True, "stage_id": stage_id, **preview}
        preview = install_mod_via_transport(
            self.state.make_transport(),
            archive_file,
            **game,
            dry_run=True,
            preferred_data_root=self.state.config.data_root,
        )
        self.state.register_staged_mod(stage_id, archive_file)
        return {"ok": True, "stage_id": stage_id, **preview}

    def _handheld_or_preview(self) -> HandheldTransport | None:
        """Return the way to the handheld, or None in Preview Mode."""
        return None if self.state.demo_mode and self.state.transport_override is None else self.state.make_transport()

    def _choose_mod_place(self, body: dict[str, Any]) -> dict[str, Any]:
        """The same as when the file came, but with the answers to the mod's own questions."""
        staged = self.state.get_staged_mod(str(body.get("stage_id") or ""))
        if staged is None or not staged.is_file():
            raise SafetyViolationError("The mod file is no longer ready. Choose it again.")
        game = self._mod_game(body)
        return choose_place(
            self._handheld_or_preview(), staged, game_id=game["game_id"], game_name=game["game_name"],
            install_dir=game["install_dir"], fomod_selections=_answers(body),
        )

    def _place_mod(self, body: dict[str, Any], staged: Path, *, dry_run: bool) -> dict[str, Any]:
        game = self._mod_game(body)
        own = body.get("own_folder")
        return place_mod(
            self._handheld_or_preview(), staged, game_id=game["game_id"], game_name=game["game_name"], install_dir=game["install_dir"],
            folder=str(body.get("folder") or ""), own_folder=own if isinstance(own, bool) else None,
            fomod_selections=_answers(body), dry_run=dry_run, accept_anti_cheat=body.get("accept_anti_cheat") is True,
            preferred_data_root=self.state.config.data_root,
        )

    @staticmethod
    def _mod_game(body: dict[str, Any]) -> dict[str, str]:
        return {
            "game_id": str(body.get("game_id") or ""),
            "game_name": str(body.get("game_name") or "Game"),
            "install_dir": str(body.get("install_dir") or ""),
            "adapter": str(body.get("adapter") or "generic"),
        }

    def _start_thunderstore_download(self, body: dict[str, Any]) -> None:
        """Fetch a mod and the mods it needs, and work out what adding them would do. Nothing is added yet."""
        owner, _, name = str(body.get("package") or "").rpartition("-")
        game = self._mod_game(body)
        check_can_add(game["adapter"], owner, name)
        is_demo = self.state.demo_mode and self.state.transport_override is None

        def _worker(rep: ProgressReporter) -> dict[str, Any]:
            if is_demo:
                for pct in range(0, 100, 10):
                    rep.raise_if_cancelled()
                    rep.update(pct=float(pct), message=f"Downloading {name}")
                    time.sleep(0.15)
                shown = {"file_count": 2, "total_bytes": 48_000, "overwrite_count": 0}
                return {"turned_off": [], "mods": [
                    {"stage_id": f"preview-{n}", "mod_name": n, "title": n, **shown} for n in ("Sample helper", name)
                ]}
            rep.update(message="Looking up what this mod needs")
            listing = list_installed_mods(
                self.state.make_transport(), install_dir=game["install_dir"], adapter=game["adapter"]
            )
            packages, turned_off = mods_to_add(owner, name, listing)
            ready: list[dict[str, Any]] = []
            slots: list[tuple[str, Path]] = []
            try:
                for n, package in enumerate(packages):
                    title = package["name"].replace("_", " ")
                    count = f" ({n + 1} of {len(packages)})" if len(packages) > 1 else ""

                    def _progress(done: int, total: int, n: int = n, text: str = f"Downloading {title}{count}") -> None:
                        rep.raise_if_cancelled()
                        part = 0.9 * done / total if total else 0.0
                        rep.update(pct=100.0 * (n + part) / len(packages), message=text)

                    stage_id = secrets.token_hex(8)
                    slot = self.state.get_staging_root() / f"modstage_{stage_id}"
                    slot.mkdir(parents=True)
                    slots.append((stage_id, slot))
                    _progress(0, 0)
                    archive = download_package(
                        package, slot, max_bytes=DEFAULT_MOD_ARCHIVE_MAX_BYTES, on_progress=_progress
                    )
                    rep.update(message=f"Checking {title}{count}")
                    ready.append({**self._check_staged_mod(stage_id, archive, game), "title": title})
                rep.raise_if_cancelled()
            except BaseException:
                for stage_id, slot in slots:
                    self.state.pop_staged_mod(stage_id)
                    shutil.rmtree(slot, ignore_errors=True)
                raise
            return {"mods": ready, "turned_off": turned_off}

        self._start_job("mods.thunderstore_download", _worker, needs_lock=False)

    def _start_mod_set_install(self, body: dict[str, Any]) -> None:
        """Add several checked mods in order. Stops at the first that fails, because later ones may need it."""
        game = self._mod_game(body)
        wanted = [m for m in body.get("mods") or [] if isinstance(m, dict)]
        if not wanted:
            raise SafetyViolationError("Choose a mod to add.")
        is_demo = self.state.demo_mode and self.state.transport_override is None
        if not is_demo and self._not_backed_up(body, self.state.make_transport(), self.state.config.data_root):
            return

        def _worker(rep: ProgressReporter) -> dict[str, Any]:
            added: list[str] = []
            error = ""
            transport = None if is_demo else self.state.make_transport()
            for n, mod in enumerate(wanted):
                title = str(mod.get("title") or "mod")
                staged = self.state.pop_staged_mod(str(mod.get("stage_id") or ""))
                try:
                    if error or rep.is_cancelled():
                        continue
                    count = f" ({n + 1} of {len(wanted)})" if len(wanted) > 1 else ""
                    rep.update(pct=100.0 * n / len(wanted), message=f"Adding {title}{count}")
                    if transport is None:
                        time.sleep(0.6)
                        self.state.demo_mods.setdefault(game["adapter"], []).append(
                            {"name": title, "enabled": True, "is_dir": True}
                        )
                    elif staged is None or not staged.is_file():
                        raise SafetyViolationError("The downloaded file is gone. Choose Install again.")
                    else:
                        install_mod_via_transport(
                            transport, staged, **game, dry_run=False, preferred_data_root=self.state.config.data_root
                        )
                    added.append(title)
                except (OSError, SafetyViolationError, TimeoutError, ValueError) as exc:
                    error = f"{title} could not be added. {exc}"
                finally:
                    if staged is not None:
                        shutil.rmtree(staged.parent, ignore_errors=True)
            if added:
                self.state.invalidate_cache()
            return {"added": added, "error": error, "stopped": not error and len(added) < len(wanted)}

        self._start_job("mods.install", _worker)

    def _start_nexus_download(self, body: dict[str, Any]) -> None:
        link_id = str(body.get("id") or "")
        game = self._mod_game(body)
        is_demo = self.state.demo_mode and self.state.transport_override is None
        api_key = self.state.config_snapshot().nexus_api_key.strip()

        def _worker(rep: ProgressReporter) -> dict[str, Any]:
            if is_demo:
                for pct in range(0, 100, 10):
                    rep.raise_if_cancelled()
                    rep.update(pct=float(pct), message="Downloading from Nexus Mods")
                    time.sleep(0.15)
                return {
                    "ok": True, "stage_id": "preview", "archive": "Sample mod.zip", "mod_name": "Sample mod",
                    "target_mod_dir": demo_mod_dir(game['install_dir']), "has_fomod": False, "fomod": None,
                    "file_count": 2, "total_bytes": 48_000,
                }

            def _progress(done: int, total: int) -> None:
                rep.raise_if_cancelled()
                # The last part is checking the file against the game on the handheld.
                rep.update(
                    pct=90.0 * done / total if total else None, message="Downloading from Nexus Mods",
                    bytes_done=done, bytes_total=total or None,
                )

            rep.update(message="Asking Nexus Mods for the file")
            stage_id = secrets.token_hex(8)
            slot = self.state.get_staging_root() / f"modstage_{stage_id}"
            slot.mkdir(parents=True)
            try:
                archive = download_link(
                    link_id, api_key, slot, max_bytes=DEFAULT_MOD_ARCHIVE_MAX_BYTES, on_progress=_progress
                )
                rep.update(pct=92.0, message="Checking the file")
                return self._check_staged_mod(stage_id, archive, game)
            except BaseException:
                shutil.rmtree(slot, ignore_errors=True)
                raise

        # Nothing on the handheld changes until the person agrees to install.
        self._start_job("mods.nexus_download", _worker, needs_lock=False)

    def do_POST(self) -> None:
        if not self._check_auth():
            return
        path = urllib.parse.urlparse(self.path).path

        try:
            if path == "/api/transfer/upload":
                self._handle_streamed_transfer_upload()
                return
            if path == "/api/emulation/add-game":
                self._handle_rom_upload()
                return
            if path == "/api/mods/stage":
                self._handle_streamed_mod_stage()
                return
            if path == "/api/playnite/file":
                name = urllib.parse.unquote((self.headers.get("X-File-Name") or "").strip())
                place = self.state.playnite.place_for_file((self.headers.get("X-Import-Name") or "").strip())
                self._stream_body_to_file(place, max_bytes=MAX_FILE_BYTES)
                self.state.playnite.took(name, place)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            body = self._read_json()

            if path.startswith("/api/playnite/"):
                self._send_json(HTTPStatus.OK, self._import_from_playnite(path, body))
                return

            if path == "/api/page":
                self.state.note_page(str(body.get("id") or ""), is_open=body.get("open") is True)
                self._send_json(HTTPStatus.OK, {"ok": True})
                if body.get("open") is True and not self.state.demo_mode and not self.state._page_seen:
                    self.state._page_seen = True
                    confirm_started()
                return

            if path.startswith("/api/updates/"):
                self._handle_update_post(path, body)
                return

            if path.startswith("/api/mods/guide-"):
                self._handle_guide_post(path, body)
                return

            if path == "/api/game-info":
                on = self.state.game_info_on()
                info = look_up_game(body, self.state.game_info_dir()) if on else None
                self._send_json(HTTPStatus.OK, {"ok": True, "enabled": on, "info": info})
                return

            if path == "/api/game-info/switch":
                on = body.get("on") is True
                if self.state.demo_mode and self.state.transport_override is None:
                    self.state.demo_game_info = on
                else:
                    with self.state.edit_config() as cfg:
                        cfg.game_info_enabled = on
                        save_config(cfg)
                if not on:
                    forget_game_info(self.state.game_info_dir())
                self._send_json(HTTPStatus.OK, {"ok": True, "enabled": on})
                return

            if path == "/api/appearance":
                # Without "save" the page only tries a look on. Nothing is kept then.
                wanted = body.get("appearance")
                look = clean_appearance(self.state.config_snapshot().appearance if wanted is None else wanted)
                if body.get("save") is True:
                    with self.state.edit_config() as cfg:
                        cfg.appearance = look
                        save_config(cfg)
                self._send_json(HTTPStatus.OK, {"ok": True, **describe_appearance(look, with_themes=body.get("themes") is True)})
                return

            if path == "/api/mods/nexus-links/download":
                self._start_nexus_download(body)
                return

            if path == "/api/transfer/fetch":
                self._start_transfer_fetch(body)
                return

            if path == "/api/mods/thunderstore/download":
                self._start_thunderstore_download(body)
                return

            if path == "/api/mods/install-set":
                self._start_mod_set_install(body)
                return

            if path == "/api/mods/nexus-links/remove":
                gone = str(body.get("id") or "")
                if self.state.demo_mode and self.state.transport_override is None:
                    self.state.demo_nexus_links = [x for x in self.state.demo_nexus_links if x["id"] != gone]
                else:
                    remove_link(gone)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/api/setup/generate-key":
                key_out = ensure_companion_ssh_key(ssh_dir=self.state.ssh_dir)
                self._send_json(HTTPStatus.OK, key_out)
                return

            if path == "/api/setup/bootstrap-bundle":
                pub = str(body.get("pubkey") or "").strip()
                if not pub:
                    pub = ensure_companion_ssh_key(ssh_dir=self.state.ssh_dir)["public_key"]
                zip_bytes = build_handheld_bootstrap_bundle(
                    pub,
                    allowed_subnet=str(body.get("allowed_subnet") or ""),
                    include_tailscale=bool(body.get("include_tailscale", True)),
                    include_local_app=bool(body.get("include_local_app", True)),
                )
                self._send_binary(
                    HTTPStatus.OK,
                    zip_bytes,
                    content_type="application/zip",
                    filename="Pair-This-Handheld.zip",
                )
                return

            if path == "/api/setup/install-mac-app":
                from ..macos_app import install_mac_app

                raw_out_dir = str(body.get("output_dir") or "").strip()
                if sys.platform != "darwin" and not raw_out_dir:
                    raise SafetyViolationError(
                        "Ally Companion.app installation is supported on macOS hosts."
                    )
                if raw_out_dir:
                    if "\x00" in raw_out_dir or ".." in Path(raw_out_dir).parts:
                        raise SafetyViolationError(f"Invalid output_dir path: {raw_out_dir!r}")
                    target_apps = Path(raw_out_dir).expanduser()
                    use_ls = False
                elif self.state.demo_mode and not os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip():
                    target_apps = Path.home() / "Applications"
                    use_ls = sys.platform == "darwin"
                elif os.environ.get("ALLY_COMPANION_CONFIG_DIR", "").strip():
                    target_apps = Path(os.environ["ALLY_COMPANION_CONFIG_DIR"]).expanduser() / "Applications"
                    use_ls = False
                else:
                    target_apps = Path.home() / "Applications"
                    use_ls = sys.platform == "darwin"
                if not use_ls:
                    self._send_json(HTTPStatus.OK, install_mac_app(target_apps, register=False, own_window=False))
                    return

                def _mac_app_worker(rep: ProgressReporter) -> dict[str, Any]:
                    return install_mac_app(
                        target_apps, register=True, own_window=True, say=lambda text: rep.update(message=text)
                    )

                # Only changes this Mac, so nothing on the handheld has to wait for it.
                self._start_job("setup.mac_app", _mac_app_worker, needs_lock=False)
                return

            if path == "/api/setup/deploy-handheld-app":
                if self.state.demo_mode and self.state.transport_override is None:
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "version": __version__,
                            "mode": "local_handheld",
                            "install_dir": r"C:\Users\Player\AppData\Local\AllyCompanion\app",
                            "shortcuts_created": True,
                            "preview": True,
                        },
                    )
                    return
                dep_out = deploy_local_app_to_handheld(
                    self.state.make_transport(),
                    create_shortcuts=bool(body.get("create_shortcuts", True)),
                    allow_older=body.get("allow_older") is True,
                )
                self._send_operational_json(dep_out)
                return

            if path == "/api/connect/handheld/start":
                if not _can_host_run_local_handheld_mode():
                    raise SafetyViolationError("This works only on the Windows handheld itself.")
                wanted = {int(n) for n in body.get("home") or [] if isinstance(n, int)}
                # Only what Windows says now counts, and only a network the person called their home.
                home = [n for n in connected_networks() if n["index"] in wanted and n["public"]] if wanted else []
                if self.state.handheld_side:
                    self.state.handheld_side.make_room()
                self.state.set_preview(False)  # someone who looked around first means it now
                self.state.handheld_side = HandheldSide()
                self.state.handheld_side.start(home)
                self._send_json(HTTPStatus.OK, self.state.handheld_side.status())
                return

            if path == "/api/connect/handheld/stop":
                if self.state.handheld_side:
                    self.state.handheld_side.stop()
                self._send_json(HTTPStatus.OK, {"ok": True, "stage": "off", "problem": ""})
                return

            if path == "/api/setup/pin-pair":
                host = sanitize_ssh_field(str(body.get("host") or ""), "Handheld IP or hostname", allow_empty=False)
                pin, pair_port = str(body.get("pin") or "").strip(), int(body.get("pair_port") or 8766)
                # The handheld says whether it shows a PIN. Without an answer the attempt below says why.
                waiting = ask_who(host, pair_port)
                needs_pin = waiting["needs_pin"] if waiting else bool(pin)
                if needs_pin and not pin:
                    raise SafetyViolationError("This handheld shows a PIN. Type it next to the address, then choose Connect.")
                pending = PendingPinPairing(
                    handheld_host=host,
                    pin=pin,
                    needs_pin=needs_pin,
                    pair_port=pair_port,
                    allowed_subnet=str(body.get("allowed_subnet") or ""),
                    include_tailscale=bool(body.get("include_tailscale", True)),
                    ssh_dir=self.state.ssh_dir,
                )
                session = _WebPinPairing(pending)
                self.state._pin_pairing = session
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "status": "awaiting_confirmation",
                        "pairing_id": session.pairing_id,
                        "verification_code": pending.code,
                        "needs_pin": needs_pin,
                        "seconds": PAIR_APPROVAL_SECONDS,
                    },
                )
                return

            if path in ("/api/setup/pin-pair/confirm", "/api/setup/pin-pair/status", "/api/setup/pin-pair/cancel"):
                self._handle_pin_pair_step(path.rsplit("/", 1)[1], str(body.get("pairing_id") or ""))
                return

            if path == "/api/setup/demo-mode":
                self.state.set_preview(bool(body.get("enabled", True)))
                self.state.invalidate_cache()
                self._send_json(HTTPStatus.OK, {"ok": True, "demo_mode": self.state.demo_mode})
                return

            if path == "/api/setup/test-connection":
                if self.state.demo_mode and self.state.transport_override is None:
                    self._send_json(
                        HTTPStatus.OK,
                        {"ok": True, "friendly_name": "Preview Profile", "summary": "Preview Mode is on."},
                    )
                    return
                transport = self.state.make_transport()
                probe = transport.probe()
                if not probe.get("ok"):
                    self._send_json(HTTPStatus.OK, {"ok": False, **probe})
                    return
                snap = self._collect_cached_or_fresh_overview(force=True)
                vols = (snap.get("environment") or {}).get("volumes") or []
                vol_summary = ", ".join(
                    f"{v.get('letter')}: {round((v.get('free_bytes') or 0) / (1024**3))} GiB" for v in vols
                )
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "friendly_name": (snap.get("hardware") or {}).get("friendly_name", "Windows Handheld"),
                        "summary": f"Free space: {vol_summary}" if vol_summary else "",
                    },
                )
                return

            if path == "/api/config":
                with self.state.edit_config():
                    cfg = self.state.config
                    next_mode = cfg.mode
                    if "mode" in body and body["mode"] is not None:
                        raw_mode = str(body["mode"]).strip()
                        if raw_mode:
                            if raw_mode not in ("local_handheld", "remote_ssh", "auto"):
                                raise SafetyViolationError(f"Unsupported connection mode: {raw_mode!r}")
                            if raw_mode == "local_handheld" and not _can_host_run_local_handheld_mode():
                                raise SafetyViolationError(
                                    "That choice works only on the Windows handheld itself. On this computer, connect over Wi-Fi or Tailscale."
                                )
                            next_mode = raw_mode
                    next_host = (
                        sanitize_ssh_field(str(body["host"]), "Handheld host", allow_empty=True)
                        if "host" in body
                        else cfg.host
                    )
                    next_user = (
                        sanitize_ssh_field(
                            str(body["ssh_user"]),
                            "Handheld username",
                            allow_empty=True,
                            allow_spaces=True,
                        )
                        if "ssh_user" in body
                        else cfg.ssh_user
                    )
                    next_key = (
                        sanitize_ssh_key_path(str(body["ssh_key"]))
                        if "ssh_key" in body
                        else cfg.ssh_key
                    )
                    next_port = cfg.port
                    if "port" in body and body["port"] is not None:
                        if isinstance(body["port"], bool):
                            raise SafetyViolationError("The port must be a number from 1 to 65535.")
                        port_val = int(body["port"])
                        if not (1 <= port_val <= 65535):
                            raise SafetyViolationError("The port must be a number from 1 to 65535.")
                        next_port = port_val
                    next_nexus = cfg.nexus_api_key
                    if body.get("clear_nexus_key"):
                        next_nexus = ""
                    elif "nexus_api_key" in body:
                        nkey = str(body["nexus_api_key"] or "").strip()
                        if any(ord(c) < 32 for c in nkey):
                            raise ValueError("The key contains characters that don't belong in it. Copy it again from Nexus Mods.")
                        next_nexus = nkey

                    shared_changes: dict[str, Any] = {}
                    next_data_root = cfg.data_root
                    if "data_root" in body:
                        raw_dr = str(body.get("data_root") or "").strip()
                        next_data_root = assert_safe_windows_target(raw_dr) if raw_dr else ""
                        shared_changes["data_root"] = next_data_root

                    next_xclient = cfg.xbox_remote_play_client
                    if "xbox_remote_play_client" in body:
                        xclient = str(body.get("xbox_remote_play_client") or "xbox_app").strip()
                        if xclient in ("xbox_app", "better_xcloud", "greenlight"):
                            next_xclient = xclient
                            shared_changes["xbox_remote_play_client"] = xclient

                    next_pchost = cfg.pc_streaming_host
                    if "pc_streaming_host" in body:
                        next_pchost = sanitize_ssh_field(
                            str(body.get("pc_streaming_host") or ""),
                            "PC streaming host",
                            allow_empty=True,
                        )
                        shared_changes["pc_streaming_host"] = next_pchost

                    next_emu_root = cfg.custom_emulation_root
                    if "custom_emulation_root" in body:
                        raw_emu = str(body.get("custom_emulation_root") or "").strip()
                        next_emu_root = assert_safe_windows_target(raw_emu) if raw_emu else ""
                        shared_changes["custom_emulation_root"] = next_emu_root

                    next_hidden = cfg.hidden_features
                    if "hidden_features" in body and isinstance(body["hidden_features"], list):
                        next_hidden = sorted({str(x).strip().lower() for x in body["hidden_features"] if str(x).strip()})
                        shared_changes["hidden_features"] = list(next_hidden)

                    next_enabled = cfg.enabled_features
                    if "enabled_features" in body and isinstance(body["enabled_features"], list):
                        next_enabled = sorted({str(x).strip().lower() for x in body["enabled_features"] if str(x).strip()})
                        shared_changes["enabled_features"] = list(next_enabled)

                    cfg.mode = next_mode
                    cfg.host = next_host
                    cfg.ssh_user = next_user
                    cfg.ssh_key = next_key
                    cfg.port = next_port
                    cfg.nexus_api_key = next_nexus
                    cfg.data_root = next_data_root
                    cfg.xbox_remote_play_client = next_xclient
                    cfg.pc_streaming_host = next_pchost
                    cfg.custom_emulation_root = next_emu_root
                    cfg.hidden_features = next_hidden
                    cfg.enabled_features = next_enabled

                    conn_changed = any(
                        k in body for k in ("mode", "host", "ssh_user", "ssh_key", "port", "data_root")
                    )
                    if conn_changed and (cfg.host.strip() or cfg.mode == "local_handheld"):
                        active_id = str(cfg.active_device_id or "").strip()
                        existing_entry = next(
                            (d for d in (cfg.devices or []) if str(d.get("id") or "") == active_id),
                            cfg.devices[0] if cfg.devices else None,
                        )
                        target_dev_id = (
                            str(existing_entry.get("id") or active_id)
                            if existing_entry is not None
                            else active_id
                        )
                        target_dev_name = (
                            str(existing_entry.get("name") or cfg.host or "This Windows Handheld")
                            if existing_entry is not None
                            else (cfg.host.strip() or "This Windows Handheld")
                        )
                        cfg.upsert_device(
                            device_id=target_dev_id,
                            name=target_dev_name,
                            mode=cfg.mode,
                            host=cfg.host,
                            ssh_user=cfg.ssh_user,
                            ssh_key=cfg.ssh_key,
                            port=cfg.port,
                            data_root=cfg.data_root,
                            mac_address=str(existing_entry.get("mac_address") or "") if existing_entry else "",
                            activate=True,
                        )
                    save_config(cfg)
                    if shared_changes and self.state.should_track_sync_mutations():
                        record_local_mutation(
                            cfg,
                            shared_settings_changes=shared_changes,
                            activity_action="settings_update",
                            activity_summary="Updated shared companion settings",
                        )
                self.state.invalidate_cache()
                self._send_json(HTTPStatus.OK, {"ok": True, "config": self._public_config()})
                return

            if path == "/api/config/import":
                raw_payload = body.get("raw_json") if "raw_json" in body else (body.get("config") or body)
                # Tried on a copy first: a file that cannot be used leaves everything as it is, Preview Mode too.
                tried = import_config_json(raw_payload, existing_cfg=self.state.real_config_snapshot())
                if tried.get_devices():
                    self.state.set_preview(False)
                with self.state.edit_config():
                    imported_cfg = import_config_json(raw_payload, existing_cfg=self.state.config)
                    imp_devs = imported_cfg.get_devices()
                    if imp_devs and imported_cfg.active_device_id not in [str(d.get("id") or "") for d in imp_devs]:
                        imported_cfg.select_device(str(imp_devs[0]["id"]))
                    imported_cfg.practice = self.state.config.practice  # type: ignore[misc]
                    save_config(imported_cfg)
                self.state.replace_config(imported_cfg)
                self.state.invalidate_cache()
                self._send_json(HTTPStatus.OK, {"ok": True, "config": self._public_config()})
                return

            if path == "/api/devices/upsert":
                req_dev_mode = str(body.get("mode") or "").strip()
                if req_dev_mode == "local_handheld" and not _can_host_run_local_handheld_mode():
                    raise SafetyViolationError(
                        "That choice works only on the Windows handheld itself. On this computer, connect over Wi-Fi or Tailscale."
                    )
                activate_flag = bool(body.get("activate", True))
                if activate_flag:
                    self.state.real_config_snapshot().upsert_device(body, activate=True)  # refuses wrong details here
                    self.state.set_preview(False)
                with self.state.edit_config():
                    entry = self.state.config.upsert_device(body, activate=activate_flag)
                    save_config(self.state.config)
                self.state.invalidate_cache()
                self._send_json(HTTPStatus.OK, {"ok": True, "device": entry, "config": self._public_config()})
                return

            if path == "/api/devices/select":
                self.state.real_config_snapshot().select_device(str(body.get("device_id") or ""))
                self.state.set_preview(False)
                with self.state.edit_config():
                    selected = self.state.config.select_device(str(body.get("device_id") or ""))
                    save_config(self.state.config)
                self.state.invalidate_cache()
                self._send_json(HTTPStatus.OK, {"ok": True, "device": selected})
                return

            if path == "/api/devices/remove":
                target_id = str(body.get("device_id") or "").strip()
                with self.state.edit_config():
                    kept = [d for d in self.state.config.get_devices() if str(d.get("id") or "") != target_id]
                    self.state.config.devices = kept
                    if not kept:
                        self.state.config.active_device_id = ""
                        self.state.config.host = ""
                        self.state.config.ssh_user = ""
                        self.state.config.ssh_key = ""
                        self.state.config.mode = "remote_ssh"
                    elif self.state.config.active_device_id == target_id or not self.state.config.active_device_id:
                        self.state.config.select_device(str(kept[0]["id"]))
                    save_config(self.state.config)
                self.state.invalidate_cache()
                self._send_json(HTTPStatus.OK, {"ok": True, "config": self._public_config()})
                return

            if path == "/api/devices/wake":
                mac = str(body.get("mac_address") or "")
                bcast = str(body.get("broadcast_ip") or "255.255.255.255")
                wport = int(body.get("port") or 9)
                self._send_json(HTTPStatus.OK, send_wake_on_lan(mac, broadcast_ip=bcast, port=wport))
                return

            if path == "/api/jobs/cancel":
                cancelled = self.state.job_manager.cancel(str(body.get("job_id") or ""))
                self._send_json(HTTPStatus.OK, {"ok": True, "cancelled": cancelled})
                return

            if path == "/api/mobile/pair-start":
                with self.state._config_lock:
                    mob_enabled_flag = self.state.config.mobile_enabled
                if mob_enabled_flag is False:
                    raise SafetyViolationError(
                        "Phone pairing is turned off. Choose Turn On Phone Pairing first."
                    )
                from ..api.pairing import render_pairing_card_svg

                pm, tls_id, endpoints = self.state.get_mobile_pairing_context(start_listener=True)
                sess = pm.start_pairing(
                    spki_sha256_b64url=tls_id.spki_sha256_b64url,
                    endpoints=endpoints,
                )
                qr_svg = render_pairing_card_svg(sess)
                cli_sub = "agent" if sess.role == "handheld" else "bridge"
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "uri": sess.uri,
                        "manual_code": sess.manual_code,
                        "spki_sha256": sess.spki_sha256,
                        "device_id": sess.device_id,
                        "device_name": sess.device_name,
                        "role": sess.role,
                        "endpoints": list(sess.endpoints),
                        "ttl_seconds": sess.ttl_seconds,
                        "qr_svg": qr_svg,
                        "cli_command": f"ally-companion {cli_sub} --pair",
                        "listener_active": self.state._mobile_tls_server is not None,
                        "devices": pm.list_devices(include_revoked=False),
                    },
                )
                return

            if path == "/api/mobile/rotate-tls":
                self._send_json(HTTPStatus.OK, self.state.rotate_mobile_tls_identity())
                return

            if path == "/api/mobile/revoke":
                pm, _, _ = self.state.get_mobile_pairing_context()
                if bool(body.get("revoke_all", False)):
                    revoked_count = pm.revoke_all()
                    self._send_json(
                        HTTPStatus.OK,
                        {
                            "ok": True,
                            "revoked_count": revoked_count,
                            "devices": pm.list_devices(include_revoked=False),
                        },
                    )
                    return
                cid = str(body.get("client_id") or "").strip()
                if not cid:
                    raise ValueError("client_id is required to revoke a paired mobile device.")
                revoked = pm.revoke_device(cid)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "revoked": revoked,
                        "client_id": cid,
                        "devices": pm.list_devices(include_revoked=False),
                    },
                )
                return

            if path == "/api/mods/exclude":
                name = str(body.get("name") or "").strip()
                if name:
                    with self.state.edit_config():
                        current = list(self.state.config.excluded_games or [])
                        if name not in current:
                            current.append(name)
                        self.state.config.excluded_games = current
                        save_config(self.state.config)
                        if self.state.should_track_sync_mutations():
                            record_local_mutation(
                                self.state.config,
                                excluded_game_changes={name: True},
                                activity_action="exclude_game",
                                activity_summary=f"Hidden {name}",
                            )
                    self.state.invalidate_cache()
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/api/mods/unexclude":
                name = str(body.get("name") or "").strip()
                if name:
                    with self.state.edit_config():
                        if self.state.config.excluded_games:
                            nl = name.lower()
                            self.state.config.excluded_games = [
                                g for g in self.state.config.excluded_games if g.strip().lower() != nl
                            ]
                            save_config(self.state.config)
                        if self.state.should_track_sync_mutations():
                            record_local_mutation(
                                self.state.config,
                                excluded_game_changes={name: False},
                                activity_action="unexclude_game",
                                activity_summary=f"Restored {name}",
                            )
                    self.state.invalidate_cache()
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/api/mods/custom-add":
                with self.state.edit_config():
                    entry = self.state.config.add_custom_mod_target(
                        str(body.get("name") or ""),
                        str(body.get("install_dir") or ""),
                        adapter=str(body.get("adapter") or "generic"),
                    )
                    save_config(self.state.config)
                    if self.state.should_track_sync_mutations():
                        record_local_mutation(
                            self.state.config,
                            custom_target_upserts=[entry],
                            activity_action="custom_mod_add",
                            activity_summary=f"Added custom mod folder {entry.get('name', '')}",
                        )
                self.state.invalidate_cache()
                self._send_json(HTTPStatus.OK, {"ok": True, "target": entry})
                return

            if path == "/api/mods/custom-remove":
                req_id = str(body.get("id_or_name") or "").strip()
                with self.state.edit_config():
                    existing_ids = {str(t.get("id") or "") for t in (self.state.config.custom_mod_targets or [])}
                    removed = self.state.config.remove_custom_mod_target(req_id)
                    remaining_ids = {str(t.get("id") or "") for t in (self.state.config.custom_mod_targets or [])}
                    removed_ids = sorted(existing_ids - remaining_ids)
                    save_config(self.state.config)
                    if removed_ids and self.state.should_track_sync_mutations():
                        record_local_mutation(
                            self.state.config,
                            custom_target_removals=removed_ids,
                            activity_action="custom_mod_remove",
                            activity_summary=f"Removed custom mod folder {req_id}",
                        )
                self.state.invalidate_cache()
                self._send_json(HTTPStatus.OK, {"ok": True, "removed": removed})
                return

            if path == "/api/sync/run" and not (self.state.demo_mode and self.state.transport_override is None):
                with self.state._config_lock:
                    if self.state.config.resolved_mode() == "local_handheld":
                        raise SafetyViolationError(
                            "Bidirectional sync runs from a paired PC or Mac companion; local handheld edits are saved automatically."
                        )

            if path == "/api/sync/run" and bool(body.get("mirror_saves", False)):
                self._start_save_sync()
                return

            if path == "/api/problem-report":
                with self.state._cache_lock:
                    seen = self.state._cached_overview
                demo = self.state.demo_mode and self.state.transport_override is None
                said = body.get("messages")
                cfg = self.state.config_snapshot()
                overview = self._collect_cached_or_fresh_overview() if demo else seen or self._last_saved_overview()
                report = build_problem_report(
                    cfg,
                    overview=overview,
                    messages=said if isinstance(said, list) else (),
                    connected=body["connected"] if isinstance(body.get("connected"), bool) else None,
                    preview=demo,
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "report": report, "form": form_answers(cfg, overview)})
                return

            if path.startswith("/api/saves/auto"):
                self._send_json(HTTPStatus.OK, self._change_auto_backups(path, body))
                return

            if path in ("/api/playtime/on", "/api/playtime/off"):
                on, delete_data = path.endswith("/on"), body.get("delete_data") is True
                if on and delete_data:
                    raise SafetyViolationError("Play time can only be deleted while it is turned off.")
                job = self.state.playtime.switch(on, delete_data=delete_data)
                self._send_json(HTTPStatus.OK, {"ok": True, "async": True, "job": job})
                return

            if path == "/api/saves/look-at-start":
                with self.state.edit_config() as cfg:
                    cfg.look_for_saves_at_start = body.get("on") is True
                    save_config(cfg)
                self._send_json(HTTPStatus.OK, {"ok": True, "on": body.get("on") is True})
                return

            if path in ("/api/saves/copy", "/api/saves/copy-always"):
                if self.state.config_snapshot().resolved_mode() == "local_handheld":
                    raise SafetyViolationError("Open Ally Companion on your computer to copy the backups there.")
                if path == "/api/saves/copy":
                    self._start_save_copy(str(body.get("direction") or ""))
                    return
                with self.state.edit_config() as cfg:
                    cfg.copy_saves_here = body.get("on") is True
                    save_config(cfg)
                self._send_json(HTTPStatus.OK, {"ok": True, "always": body.get("on") is True})
                return

            if self.state.demo_mode and self.state.transport_override is None:
                self._handle_demo_post(path, body)
                return

            transport = self.state.make_transport()
            data_root = self.state.config.data_root

            if path == "/api/saves/delete":
                gone_name, is_dry = str(body.get("snapshot_id") or ""), bool(body.get("dry_run", True))
                lock_ctx = (
                    contextlib.nullcontext()
                    if is_dry
                    else self.state.lock_manager.acquire("saves.delete", holder="desktop_web")
                )
                gone_cfg, gone_from = self._this_handheld()
                with lock_ctx:
                    gone = delete_save_snapshot(
                        gone_from, snapshot_id=gone_name, dry_run=is_dry, preferred_data_root=gone_cfg.data_root
                    )
                    if not is_dry and body.get("also_here") is True:
                        try:
                            gone["deleted_here"] = delete_copy_on_this_computer(gone_name, cfg=gone_cfg)
                        except OSError as exc:
                            gone["deleted_here"] = False
                            gone.setdefault("warnings", []).append(
                                f"The copy on this computer could not be deleted completely. ({exc.strerror or exc})"
                            )
                self._send_operational_json(gone)
                return

            if path == "/api/sync/run":
                with self.state._sync_lock:
                    sync_out = self.state.update_config(
                        lambda cfg: run_full_companion_sync(transport, cfg=cfg, include_saves=False)
                    )
                self.state.invalidate_cache()
                fresh = self._collect_cached_or_fresh_overview(force=True)
                self._send_operational_json(
                    {
                        **sync_out,
                        "sync_status": fresh.get("sync_status", {"state": "synced", "label": "Synced"}),
                    }
                )
                return

            if path == "/api/storage/resume-sd-restore":
                letter = assert_safe_drive_letter(str(body.get("drive_letter") or body.get("drive") or "D"))
                backup_path = str(body.get("staging_path") or "")
                keep_backup = bool(body.get("keep_staging_backup", False))
                if bool(body.get("dry_run", True)):
                    self._send_operational_json(
                        preview_or_resume_sd_restore(
                            transport, drive_letter=letter, staging_path=backup_path, dry_run=True
                        )
                    )
                    return

                def _resume_worker(rep: ProgressReporter) -> dict[str, Any]:
                    try:
                        return run_sd_resume(
                            rep, transport, letter, staging_path=backup_path, keep_staging_backup=keep_backup
                        )
                    finally:
                        self.state.invalidate_cache()

                self._start_job("sd_restore_resume", _resume_worker)
                return

            if path == "/api/storage/migrate-sd-ntfs":
                drive_letter = str(body.get("drive_letter") or body.get("drive") or "D")
                is_dry = bool(body.get("dry_run", True))
                confirm_token = str(body.get("confirm_token") or "")
                staging_drive = str(body.get("staging_drive") or "")
                volume_label = str(body.get("volume_label") or "")
                keep_staging = bool(body.get("keep_staging_backup", False))
                use_async = bool(body.get("async_job", False)) and not is_dry
                if use_async:
                    clean_let = assert_safe_drive_letter(drive_letter)
                    if clean_let == "C":
                        raise SafetyViolationError("Drive C: is the Windows system drive and can never be formatted.")
                    expected_tok = f"FORMAT-{clean_let}-TO-NTFS"
                    if confirm_token.strip() != expected_tok:
                        raise SafetyViolationError(f"Type {expected_tok} to allow {clean_let}: to be erased.")

                    def _sd_worker(rep: ProgressReporter) -> dict[str, Any]:
                        res = preview_or_migrate_sd_to_ntfs(
                            self.state.make_transport(),
                            drive_letter=clean_let,
                            dry_run=False,
                            confirm_token=confirm_token,
                            staging_drive_letter=staging_drive,
                            new_volume_label=volume_label,
                            keep_staging_backup=keep_staging,
                            progress=rep,
                        )
                        self.state.invalidate_cache()
                        if not res.get("ok", True):
                            raise SafetyViolationError(
                                str(res.get("error") or f"{clean_let}: could not be converted.")
                            )
                        return res

                    self._start_job("sd_ntfs_migrate", _sd_worker)
                    return

                lock_ctx = (
                    contextlib.nullcontext()
                    if is_dry
                    else self.state.lock_manager.acquire("storage.migrate_sd_ntfs", holder="desktop_web")
                )
                with lock_ctx:
                    out = preview_or_migrate_sd_to_ntfs(
                        transport,
                        drive_letter=drive_letter,
                        dry_run=is_dry,
                        confirm_token=confirm_token,
                        staging_drive_letter=staging_drive,
                        new_volume_label=volume_label,
                        keep_staging_backup=keep_staging,
                    )
                if not is_dry:
                    self.state.invalidate_cache()
                status_out = HTTPStatus.OK if out.get("ok", True) else HTTPStatus.BAD_REQUEST
                self._send_json(status_out, out)
                return

            if path == "/api/storage/move":
                appid = str(body.get("appid") or "")
                dest_drive = str(body.get("dest_drive") or "D")
                is_dry = bool(body.get("dry_run", True))
                use_async = bool(body.get("async_job", False)) and not is_dry
                if use_async:
                    def _move_worker(rep: ProgressReporter) -> dict[str, Any]:
                        res = run_steam_move_with_progress(
                            self.state.make_transport(),
                            appid=appid,
                            dest_drive_letter=dest_drive,
                            preferred_data_root=data_root,
                            progress=rep,
                        )
                        self.state.invalidate_cache()
                        return res

                    self._start_job("steam_move", _move_worker)
                    return

                self._change(
                    "storage.move",
                    is_dry,
                    lambda: preview_or_move_steam_game(
                        transport,
                        appid=appid,
                        dest_drive_letter=dest_drive,
                        dry_run=is_dry,
                        preferred_data_root=data_root,
                    ),
                )
                return

            if path in ("/api/storage/archive", "/api/storage/restore-archive"):
                is_dry = bool(body.get("dry_run", True))
                back = path.endswith("restore-archive")
                drive = {"dest_drive_letter": str(body.get("dest_drive") or "C")} if back else {
                    "archive_drive_letter": str(body.get("archive_drive") or "D")
                }

                def _archive(tx: HandheldTransport, **more: Any) -> dict[str, Any]:
                    run = preview_or_restore_archived_game if back else preview_or_archive_steam_game
                    return run(
                        tx, appid=str(body.get("appid") or ""), dry_run=is_dry, preferred_data_root=data_root, **drive, **more
                    )

                def _archive_worker(rep: ProgressReporter) -> dict[str, Any]:
                    rep.update(pct=1.0, stage="validating", message="Checking Steam and free space")
                    try:
                        return _archive(self.state.make_transport(), progress=rep)
                    finally:
                        self.state.invalidate_cache()

                if body.get("async_job") and not is_dry:
                    self._start_job("steam_restore_archive" if back else "steam_archive", _archive_worker)
                    return
                self._change("storage.restore_archive" if back else "storage.archive", is_dry, lambda: _archive(transport))
                return

            if path == "/api/storage/close-steam":
                self._send_operational_json(request_graceful_steam_shutdown(transport))
                return

            if path == "/api/storage/clean-caches":
                is_dry = bool(body.get("dry_run", True))
                listed = body.get("paths")
                self._change(
                    "storage.clean_caches",
                    is_dry,
                    lambda: preview_or_clean_orphaned_caches(
                        transport,
                        only_paths=[str(p) for p in listed] if isinstance(listed, list) else None,
                        dry_run=is_dry,
                        preferred_data_root=data_root,
                    ),
                )
                return

            if path == "/api/saves/find":
                scan_cfg = self.state.config_snapshot()

                def _find_worker(rep: ProgressReporter) -> dict[str, Any]:
                    rep.update(message="Looking through your games. This takes about a minute.")
                    scan = find_saves(
                        self.state.make_transport(),
                        preferred_data_root=data_root,
                        custom_emulation_root=scan_cfg.custom_emulation_root or None,
                    )
                    store_scan(scan_cfg, scan, load_scan(scan_cfg)["skip"])
                    return {"ok": True, "games": len(scan["games"])}

                # Only reads, so nothing else has to wait for it. Two windows share one search.
                with self.state.saves_find_lock:
                    running = [j for j in self.state.job_manager.list_recent(50) if j.job_type == "saves.find" and j.status in ("queued", "running")]
                    if self.state.saves_find_for != scan_cfg.host:
                        running = []  # another handheld was chosen in the meantime
                    self.state.saves_find_for = scan_cfg.host
                    job = running[0] if running else self.state.job_manager.submit("saves.find", _find_worker, needs_lock=False)
                    self.state.looked_for_saves = True
                self._send_json(HTTPStatus.OK, {"ok": True, "async": True, "job": job.to_dict()})
                return

            if path == "/api/saves/backup-chosen":
                games, parts = _chosen_saves(body)
                pick_cfg, pick_from = self._this_handheld()
                scan = load_scan(pick_cfg)["scan"]
                if not scan:
                    raise SafetyViolationError("Choose Find My Saves first.")
                chosen = {*games, *parts}
                if body.get("remember") is not False:  # a backup from another page is not a choice for the next time
                    store_scan(pick_cfg, scan, [g["name"] for g in scan["games"] if g["name"] not in chosen])

                def _chosen_worker(rep: ProgressReporter) -> dict[str, Any]:
                    try:
                        made = back_up_chosen(
                            pick_from,
                            scan,
                            games=games,
                            parts=parts,
                            preferred_data_root=data_root,
                            custom_emulation_root=pick_cfg.custom_emulation_root or None,
                            progress=rep,
                        )
                    finally:
                        self.state.invalidate_cache()
                    if made.get("ok") and pick_cfg.copy_saves_here and pick_cfg.resolved_mode() != "local_handheld":
                        # The backup is made by now, so a copy that fails must not make it look as if there was none.
                        try:
                            left = _not_copied(
                                sync_save_snapshots(pick_from, cfg=pick_cfg, progress=rep, direction="to_computer")
                            )
                            made["copy_problem" if left else "copied_here"] = left or True
                        except JobCancelledError:
                            made["copy_problem"] = "You stopped it."
                        except (OSError, RuntimeError, ValueError) as exc:
                            made["copy_problem"] = str(exc)
                    return made

                self._start_job("saves.backup", _chosen_worker)
                return

            if path == "/api/saves/backup":
                is_dry = bool(body.get("dry_run", True))
                self._change("saves.backup", is_dry, lambda: run_save_backup(transport, dry_run=is_dry, preferred_data_root=data_root))
                return

            if path == "/api/saves/restore":
                is_dry = bool(body.get("dry_run", True))
                only = body.get("games")
                if only is not None and not (isinstance(only, list) and all(isinstance(n, str) for n in only)):
                    raise SafetyViolationError("The list of games to restore is not valid.")
                self._change(
                    "saves.restore",
                    is_dry,
                    lambda: preview_or_restore_save_snapshot(
                        transport,
                        snapshot_id=str(body.get("snapshot_id") or ""),
                        dry_run=is_dry,
                        preferred_data_root=data_root,
                        only_games=only,
                    ),
                )
                return

            if path == "/api/mods/places":
                self._send_operational_json(self._choose_mod_place(body))
                return

            if path == "/api/mods/install-staged":
                stage_id = str(body.get("stage_id") or "").strip()
                is_dry = bool(body.get("dry_run", False))
                if not is_dry and self._not_backed_up(body, transport, data_root):
                    return
                lock_ctx = (
                    contextlib.nullcontext()
                    if is_dry
                    else self.state.lock_manager.acquire("mods.install", holder="desktop_web")
                )
                with lock_ctx:
                    # The dialog in which someone chooses a folder stays open when it fails, so the file is still needed.
                    stays = is_dry or "folder" in body
                    staged_p = self.state.get_staged_mod(stage_id) if stays else self.state.pop_staged_mod(stage_id)
                    if staged_p is None or not staged_p.is_file():
                        raise SafetyViolationError("The mod file is no longer ready. Choose it again.")
                    try:
                        out = self._place_mod(body, staged_p, dry_run=is_dry) if "folder" in body else install_mod_via_transport(
                            transport,
                            staged_p,
                            game_id=str(body.get("game_id") or ""),
                            game_name=str(body.get("game_name") or "Game"),
                            install_dir=str(body.get("install_dir") or ""),
                            adapter=str(body.get("adapter") or "generic"),
                            fomod_selections=_answers(body),
                            dry_run=is_dry,
                            preferred_data_root=data_root,
                        )
                        if not is_dry:
                            self.state.invalidate_cache()
                            self.state.pop_staged_mod(stage_id)
                            stays = False
                        self._send_operational_json(out)
                    finally:
                        if not stays:
                            parent = staged_p.parent
                            staged_p.unlink(missing_ok=True)
                            try:
                                parent.rmdir()
                            except OSError:
                                pass
                return

            if path == "/api/mods/toggle":
                is_dry = bool(body.get("dry_run", False))
                if not is_dry and self._not_backed_up(body, transport, data_root):
                    return
                self._change(
                    "mods.toggle",
                    is_dry,
                    lambda: toggle_or_remove_mod_via_transport(
                        transport,
                        game_name=str(body.get("game_name") or "Game"),
                        install_dir=str(body.get("install_dir") or ""),
                        adapter=str(body.get("adapter") or "generic"),
                        mod_name=str(body.get("mod_name") or ""),
                        action=str(body.get("action") or ""),
                        dry_run=is_dry,
                        preferred_data_root=data_root,
                    ),
                )
                return

            if path == "/api/mods/rollback":
                is_dry = bool(body.get("dry_run", True))
                if not is_dry and self._not_backed_up(body, transport, data_root):
                    return
                self._change(
                    "mods.rollback",
                    is_dry,
                    lambda: rollback_mod_backup_via_transport(
                        transport,
                        backup_id=str(body.get("backup_id") or ""),
                        dry_run=is_dry,
                        preferred_data_root=data_root,
                    ),
                )
                return

            if path == "/api/mods/update-check":

                raw_adapter = str(body.get("adapter") or "generic").strip()
                game_name = str(body.get("game_name") or "").strip()
                adapter = (
                    raw_adapter.lower()
                    if raw_adapter.lower() in ("all", "generic")
                    else normalize_mod_adapter(raw_adapter, game_name)
                )
                install_dir = str(body.get("install_dir") or "").strip()
                live = bool(body.get("live", True))
                mods_list: list[dict[str, Any]] = []
                if install_dir and not self.state.demo_mode:
                    with contextlib.suppress(SafetyViolationError):
                        mods_list = list_installed_mods(
                            transport,
                            install_dir=install_dir,
                            adapter=adapter,
                        ).get("mods", [])
                elif self.state.demo_mode and adapter == "smapi":
                    mods_list = [
                        {
                            "name": "LookupAnything",
                            "enabled": True,
                            "unique_id": "Pathoschild.LookupAnything",
                            "version": "1.44.0",
                        }
                    ]

                known_ids = [
                    {"id": str(m["unique_id"]), "installedVersion": str(m.get("version") or "0.0.1")}
                    for m in mods_list
                    if isinstance(m, dict) and m.get("unique_id")
                ]
                can_go_online = live and not self.state.demo_mode
                was_asked = can_go_online and adapter == "smapi" and bool(known_ids)
                answer: list[dict[str, Any]] | None = []
                if was_asked:
                    try:
                        answer = search_smapi_mods(known_ids)
                    except (OSError, ValueError):
                        answer = None
                installed_updates = answer or []
                cat = [] if adapter == "generic" else curated_loaders(adapter=adapter, live=can_go_online)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "adapter": adapter,
                        "live": live,
                        "installed_count": len(mods_list),
                        "installed_updates": installed_updates,
                        "updates_available_count": sum(1 for u in installed_updates if u.get("suggested_update_version")),
                        "catalog_entries": cat,
                        "summary": update_check_message(adapter, was_asked, answer, cat),
                    },
                )
                return

            if path == "/api/mods/patch-guard":
                if body.get("set_update_on_launch"):
                    is_dry = bool(body.get("dry_run", True))
                    self._change(
                        "mods.patch_guard",
                        is_dry,
                        lambda: set_steam_update_on_launch_guard(
                            transport,
                            acf_path=str(body.get("acf_path") or ""),
                            enable=bool(body.get("enable", True)),
                            dry_run=is_dry,
                        ),
                        forget=False,
                    )
                    return
                self._send_operational_json(
                    check_game_update_mod_guard(
                        transport,
                        appid=str(body.get("appid") or ""),
                        install_dir=str(body.get("install_dir") or ""),
                        adapter=str(body.get("adapter") or "generic"),
                        preferred_data_root=data_root,
                        acknowledge=bool(body.get("acknowledge", False)),
                    )
                )
                return

            if path == "/api/mods/profile-save":
                with self.state.lock_manager.acquire("mods.profile_save", holder="desktop_web"):
                    out = save_mod_profile(
                        transport,
                        game_id=str(body.get("game_id") or ""),
                        game_name=str(body.get("game_name") or "Game"),
                        install_dir=str(body.get("install_dir") or ""),
                        adapter=str(body.get("adapter") or "generic"),
                        profile_name=str(body.get("profile_name") or ""),
                        preferred_data_root=data_root,
                    )
                self._send_operational_json(out)
                return

            if path == "/api/mods/profile-apply":
                is_dry = bool(body.get("dry_run", True))
                if not is_dry and self._not_backed_up(body, transport, data_root):
                    return
                self._change(
                    "mods.profile_apply",
                    is_dry,
                    lambda: apply_mod_profile(
                        transport,
                        game_id=str(body.get("game_id") or ""),
                        game_name=str(body.get("game_name") or "Game"),
                        install_dir=str(body.get("install_dir") or ""),
                        adapter=str(body.get("adapter") or "generic"),
                        profile_name=str(body.get("profile_name") or ""),
                        dry_run=is_dry,
                        preferred_data_root=data_root,
                    ),
                )
                return

            if path == "/api/streaming/launch":
                self._send_operational_json(
                    launch_streaming_app(
                        transport,
                        str(body.get("app_id") or ""),
                        dry_run=bool(body.get("dry_run", False)),
                    )
                )
                return

            if path == "/api/emudeck/backup-saves":
                is_dry = bool(body.get("dry_run", True))
                self._change(
                    "emudeck.backup_saves",
                    is_dry,
                    lambda: backup_emudeck_saves(
                        transport,
                        dry_run=is_dry,
                        preferred_data_root=data_root,
                    ),
                    forget=False,
                )
                return

            if path == "/api/controller/backup":
                is_dry = bool(body.get("dry_run", True))
                self._change(
                    "controller.backup",
                    is_dry,
                    lambda: backup_controller_profiles(
                        transport,
                        dry_run=is_dry,
                        preferred_data_root=data_root,
                    ),
                    forget=False,
                )
                return

            if path == "/api/controller/restore":
                is_dry = bool(body.get("dry_run", True))
                self._change(
                    "controller.restore",
                    is_dry,
                    lambda: restore_controller_profiles(
                        transport,
                        archive_name=str(body.get("archive_name") or ""),
                        dry_run=is_dry,
                        preferred_data_root=data_root,
                    ),
                    forget=False,
                )
                return

            if path == "/api/presets/apply":
                is_dry = bool(body.get("dry_run", True))
                self._change("presets.apply", is_dry, lambda: apply_preset(transport, str(body.get("preset_id") or ""), dry_run=is_dry))
                return

            if path == "/api/capabilities/setup":
                cap_id = str(body.get("capability_id") or "").strip().lower()
                act_id = str(body.get("action_id") or "").strip().lower()
                raw_params = body.get("params")
                is_awake_setup = bool(transport.probe().get("ok"))
                active_setup_tp = transport if is_awake_setup else None
                cached_setup_snap: dict[str, Any] | None = None
                if not is_awake_setup:
                    with self.state._cache_lock:
                        if isinstance(self.state._cached_overview, dict):
                            cached_setup_snap = dict(self.state._cached_overview)

                def _run_setup(cfg: CompanionConfig) -> dict[str, Any]:
                    nonlocal cached_setup_snap
                    if not is_awake_setup and cached_setup_snap is None and self.state.should_track_sync_mutations() and cfg.resolved_mode() == "remote_ssh":
                        with contextlib.suppress(SafetyViolationError, OSError, ValueError):
                            loaded_setup_snap = load_cached_handheld_snapshot(cfg=cfg)
                            if isinstance(loaded_setup_snap, dict):
                                cached_setup_snap = loaded_setup_snap
                    shared_before = capture_shared_settings(cfg)

                    out = run_capability_setup_action(
                        active_setup_tp,
                        cfg,
                        capability_id=cap_id,
                        action_id=act_id,
                        params=raw_params,
                    )
                    if not is_awake_setup and isinstance(cached_setup_snap, dict) and cached_setup_snap:
                        refreshed_caps = inspect_capabilities(None, cfg, snapshot=cached_setup_snap)
                        if cap_id in refreshed_caps.get("capabilities", {}):
                            out["updated_capability"] = refreshed_caps["capabilities"][cap_id]
                    # Compared first, because saving takes over what another program changed meanwhile.
                    shared_diff, upserted_targets = diff_shared_settings(cfg, shared_before)
                    save_config(cfg)
                    if (shared_diff or upserted_targets) and self.state.should_track_sync_mutations():
                        record_local_mutation(
                            cfg,
                            shared_settings_changes=shared_diff or None,
                            custom_target_upserts=upserted_targets or None,
                            activity_action=f"capability_setup:{cap_id}.{act_id}",
                            activity_summary=str(out.get("message") or f"Configured {cap_id}"),
                        )
                    return out

                with self.state.lock_manager.acquire("capabilities.setup", holder="desktop_web"):
                    out = self.state.update_config(_run_setup)
                if cap_id == "phone_companion" and act_id == "disable_phone_companion":
                    self.state.stop_mobile_tls_server()
                self.state.invalidate_cache()
                self._send_operational_json(out)
                return

            if path == "/api/startup/toggle":
                name = str(body.get("name") or "").strip()
                if "enabled" not in body or not isinstance(body.get("enabled"), bool):
                    raise ValueError("'enabled' boolean is required.")
                enabled_val = bool(body["enabled"])
                with self.state.lock_manager.acquire("startup.toggle", holder="desktop_web"):
                    out = set_user_startup_app_enabled(
                        transport,
                        name=name,
                        enabled=enabled_val,
                        backup_dir=config_dir(),
                    )
                self.state.invalidate_cache()
                self._send_operational_json(out)
                return

            if path == "/api/startup/restore":
                with self.state.lock_manager.acquire("startup.restore", holder="desktop_web"):
                    out = restore_user_startup_defaults(
                        transport,
                        backup_dir=config_dir(),
                    )
                self.state.invalidate_cache()
                self._send_operational_json(out)
                return

            if path == "/api/computers/remove":
                cfg = self.state.config_snapshot()
                if body.get("device") != _which_handheld(cfg):
                    raise SafetyViolationError("Another handheld was chosen meanwhile, so nothing was removed. Look at its list first.")
                with self.state.lock_manager.acquire("computers.remove", holder="desktop_web"):
                    out = remove_computer(transport, str(body.get("fingerprint") or ""), ssh_key=cfg.ssh_key)
                self._send_json(HTTPStatus.OK, out)
                return

            if path == "/api/rescue/close":
                raw_pid = body.get("pid")
                if isinstance(raw_pid, bool) or raw_pid is None:
                    raise ValueError("Valid integer 'pid' is required.")
                pid_val = int(raw_pid)
                proc_name = str(body.get("process_name") or "").strip()
                force_val = bool(body.get("force", False))
                with self.state.lock_manager.acquire("rescue.close", holder="desktop_web"):
                    out = close_hung_application(
                        transport,
                        pid=pid_val,
                        process_name=proc_name,
                        force=force_val,
                    )
                self._send_operational_json(out)
                return

            if path == "/api/power/action":
                action = str(body.get("action") or "hibernate").strip().lower()
                if action not in POWER_ACTIONS:
                    raise SafetyViolationError(
                        f"Unsupported power action {action!r}. Allowed: hibernate, sleep, restart."
                    )
                is_dry = bool(body.get("dry_run", True))
                confirm_disc = bool(body.get("confirm_disconnect", False))
                warn_msg = (
                    f"Running '{action}' will put the handheld into {action} and disconnect Ally Companion until you press the power button."
                )
                if is_dry:
                    active_lock = self.state.lock_manager.current_lock()
                    summary = (
                        f"Another handheld operation is active ({active_lock.get('operation', 'operation')}). Wait for it to finish first."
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
                            "summary": summary,
                        },
                    )
                    return
                if not confirm_disc:
                    raise SafetyViolationError(
                        "confirm_disconnect=true is required before putting the handheld into sleep, hibernate, or restart."
                    )
                local_device = self.state.config_snapshot().resolved_mode() == "local_handheld"

                def _power_worker(rep: ProgressReporter) -> dict[str, Any]:
                    try:
                        return run_power_action(rep, transport, action, delay_seconds=0.35, local_device=local_device)
                    finally:
                        self.state.invalidate_cache()

                probe = transport.probe()
                if not probe.get("ok"):
                    raise SafetyViolationError(
                        str(probe.get("message") or "Handheld is currently offline or asleep.")
                    )
                if self.state.lock_manager.current_lock() is None:
                    check_power_action_allowed(transport, action)
                # submit() takes the operation lock itself and refuses if another task holds it.
                job = self.state.job_manager.submit(f"power.{action}", _power_worker)
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "ok": True,
                        "dry_run": False,
                        "action": action,
                        "scheduled_in_ms": 350,
                        "will_disconnect": True,
                        "outcome": "pending",
                        "job": job.to_dict(),
                        "summary": f"Sending {action}. Wait for confirmation before putting the handheld in a bag.",
                    },
                )
                return

            if path == "/api/media/export":
                dest_path = _media_export_dest(body)
                raw_paths = body.get("remote_paths")
                if raw_paths is not None and not isinstance(raw_paths, list):
                    raise ValueError("remote_paths must be a list of strings when provided.")
                rem_paths = [str(p) for p in raw_paths] if isinstance(raw_paths, list) else None
                latest_n = int(body.get("latest_count") if body.get("latest_count") is not None else 20)
                if body.get("background"):
                    source = str(body.get("source") or "all")

                    def _capture_worker(rep: ProgressReporter) -> dict[str, Any]:
                        rep.update(message="Looking for new captures")
                        out = export_media_to_local(
                            self.state.make_transport(),
                            dest_dir=dest_path,
                            remote_paths=rem_paths,
                            latest_count=EVERY_CAPTURE,
                            source=source,
                            progress=rep,
                            timeout=900,
                        )
                        # The page asks for every job's result again and again, so leave the long lists out.
                        return {k: v for k, v in out.items() if k not in ("exported", "skipped")}

                    # This only reads the handheld and can take minutes, so it has a lock of its own.
                    job = self.state.job_manager.submit(
                        "media.export",
                        _capture_worker,
                        lock_manager=OperationLockManager(config_dir() / "captures.lock"),
                    )
                    self._send_json(HTTPStatus.OK, {"ok": True, "async": True, "job": job.to_dict()})
                    return

                with self.state.lock_manager.acquire("media.export", holder="desktop_web"):
                    out = export_media_to_local(
                        transport,
                        dest_dir=dest_path,
                        remote_paths=rem_paths,
                        latest_count=latest_n,
                    )
                self._send_operational_json(out)
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint."})
        except OperationLockedError as exc:
            self._send_json(HTTPStatus.CONFLICT, {"error": str(exc), **exc.to_dict()})
        except FileNotFoundError as exc:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
        except _PLAIN_ERRORS as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": plain_error(exc)})

    def _handle_demo_post(self, path: str, body: dict[str, Any]) -> None:
        default_dry = path not in (
            "/api/mods/install-staged",
            "/api/mods/toggle",
            "/api/mods/profile-save",
            "/api/capabilities/setup",
            "/api/startup/toggle",
            "/api/startup/restore",
            "/api/rescue/close",
            "/api/media/export",
        )
        is_dry = bool(body.get("dry_run", default_dry))
        demo_lock_ops = {
            "/api/presets/apply": "presets.apply",
            "/api/saves/backup": "saves.backup",
            "/api/saves/restore": "saves.restore",
            "/api/saves/delete": "saves.delete",
            "/api/storage/move": "storage.move",
            "/api/storage/archive": "storage.archive",
            "/api/storage/restore-archive": "storage.restore_archive",
            "/api/storage/migrate-sd-ntfs": "storage.migrate_sd_ntfs",
            "/api/storage/clean-caches": "storage.clean_caches",
            "/api/mods/install-staged": "mods.install",
            "/api/mods/toggle": "mods.toggle",
            "/api/mods/rollback": "mods.rollback",
            "/api/mods/profile-save": "mods.profile_save",
            "/api/mods/profile-apply": "mods.profile_apply",
            "/api/emudeck/backup-saves": "emudeck.backup_saves",
            "/api/controller/backup": "controller.backup",
            "/api/controller/restore": "controller.restore",
            "/api/capabilities/setup": "capabilities.setup",
            "/api/startup/toggle": "startup.toggle",
            "/api/startup/restore": "startup.restore",
            "/api/rescue/close": "rescue.close",
            "/api/media/export": "media.export",
            "/api/power/action": "power.action",
        }
        lock_op = ""
        if path in demo_lock_ops and not is_dry and not body.get("async_job"):  # a job takes the lock itself
            lock_op = demo_lock_ops[path]
        if lock_op:
            # Only asks whether something else is running. Held until the answer is sent, it could refuse the next click.
            self.state.lock_manager.acquire(lock_op, holder="desktop_web").release()
        self._handle_demo_post_unlocked(path, body, is_dry)

    def _start_demo_save_job(self, path: str, body: dict[str, Any]) -> None:
        names = [g["name"] for g in demo_save_scan()["games"]]
        steps = names
        parts: dict[str, list[str]] = {}
        if path == "/api/saves/backup-chosen":
            games, parts = _chosen_saves(body)
            steps = [n for n in names if n in games or n in parts]
            if not steps:
                raise SafetyViolationError("Choose at least one game to back up.")
            if body.get("remember") is not False:
                self.state.demo_skipped_saves = [n for n in names if n not in steps]
        finding = path == "/api/saves/find"

        def _worker(rep: ProgressReporter) -> dict[str, Any]:
            for n, name in enumerate(steps):
                rep.raise_if_cancelled()
                if finding:
                    rep.update(message="Looking through your games. This takes about a minute.")
                else:
                    rep.update(pct=100.0 * n / len(steps), message=f"{name} ({n + 1} of {len(steps)})")
                time.sleep(0.25)
                if not finding and (name not in parts or name not in self.state.demo_backups):
                    self.state.demo_backups[name] = {"at": int(time.time()), "single_saves": name in parts}
            made = {
                "ok": True, "preview": True, "backup_dir": "D:\\AllyCompanion\\Saves",
                "games_saved": len(steps), "games_asked": len(steps), "error": "", "warnings": [],
            }
            if not finding and self.state.config.copy_saves_here:
                self.state.demo_copy_backups()
                made["copied_here"] = True
            return made

        self.state.looked_for_saves = self.state.looked_for_saves or finding
        job = self.state.job_manager.submit(
            "saves.find" if finding else "saves.backup", _worker, needs_lock=not finding
        )
        self._send_json(HTTPStatus.OK, {"ok": True, "async": True, "job": job.to_dict()})

    def _handle_demo_post_unlocked(self, path: str, body: dict[str, Any], is_dry: bool) -> None:
        if path in ("/api/saves/find", "/api/saves/backup-chosen"):
            self._start_demo_save_job(path, body)
            return
        if path == "/api/computers/remove":
            self.state.demo_computers = [c for c in self.state.demo_computers if c["fingerprint"] != body.get("fingerprint")]
            self._send_json(HTTPStatus.OK, {"ok": True})
            return
        if path == "/api/presets/apply":
            self._send_json(
                HTTPStatus.OK,
                {
                    "dry_run": is_dry,
                    "ok": True,
                    "summary": demo_preset_summary(str(body.get("preset_id") or "")),
                    "output": "Preview Mode: no setting was changed.",
                },
            )
            return
        if path == "/api/saves/backup":
            self._send_json(
                HTTPStatus.OK,
                {
                    "dry_run": is_dry,
                    "ok": True,
                    "engine": "preview",
                    "backup_dir": "D:\\AllyCompanion\\Saves",
                    "games_summary": {
                        "total_games": 2,
                        "total_bytes": 18 * 1024**2,
                        "games": [
                            {"name": "Stardew Valley", "files": 6, "bytes": 4 * 1024**2},
                            {"name": "Cyberpunk 2077", "files": 8, "bytes": 14 * 1024**2},
                        ],
                    },
                },
            )
            return
        if path == "/api/saves/delete":
            name = str(body.get("snapshot_id") or "")
            listed = [
                {"snapshot_id": "ludusavi_latest", "kind": "ludusavi", "games": sorted(self.state.demo_backups)},
                *self.state.demo_old_backups,
            ]
            if name not in [b["snapshot_id"] for b in self.state.demo_old_backups]:
                raise SafetyViolationError("This backup is not on the handheld any more.")
            only = only_backup_of({"snapshots": listed}, name)
            if not is_dry:
                self.state.demo_old_backups = [b for b in self.state.demo_old_backups if b["snapshot_id"] != name]
            self._send_json(HTTPStatus.OK, {"ok": True, "dry_run": is_dry, "snapshot_id": name, "only_backup_of": only})
            return
        if path == "/api/saves/restore":
            one_game = str(body.get("snapshot_id") or "").startswith("Auto_")
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "dry_run": is_dry,
                    "snapshot_id": str(body.get("snapshot_id") or "demo"),
                    "pre_restore_snapshot_id": "pre_restore_demo",
                    "total_files": 6 if one_game else 14,
                    "restored_files": 6 if one_game else 14,
                    "total_bytes": 18 * 1024**2,
                    "targets": [
                        {"label": "Hades", "target_path": "C:\\Users\\Player\\Saved Games\\Hades", "files": 8},
                        {"label": "Stardew Valley", "target_path": "C:\\Users\\Player\\AppData\\Roaming\\StardewValley", "files": 6},
                    ][1 if one_game else 0:],
                    "safety_steps": ["Confirm no games running", "Verify SHA-256", "Create pre_restore backup"],
                },
            )
            return
        if path in ("/api/storage/move", "/api/storage/archive", "/api/storage/restore-archive"):
            sample = next((g for g in _demo_snapshot()["all_games"] if g.get("id") == str(body.get("appid") or "")), {})
            sample_name = str(sample.get("name") or "Preview Game")
            if body.get("async_job") and not is_dry:

                def _sample_transfer(rep: ProgressReporter) -> dict[str, Any]:
                    total = int(sample.get("size_bytes") or 0) or 12 * 1024**3
                    for n in range(40):
                        rep.raise_if_cancelled()
                        rep.update(bytes_done=total * n // 40, bytes_total=total, message=f"Copying {sample_name} (sample)")
                        time.sleep(0.4)
                    rep.update(message=f"Preview Mode: this is where {sample_name} would be done. Nothing was moved.")
                    return {"ok": True, "preview": True}

                sample_job = self.state.job_manager.submit(
                    {"/api/storage/move": "steam_move", "/api/storage/archive": "steam_archive"}.get(path, "steam_restore_archive"),
                    _sample_transfer,
                    needs_lock=False,
                )
                self._send_json(HTTPStatus.OK, {"ok": True, "async": True, "job": sample_job.to_dict()})
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "dry_run": is_dry,
                    "ok": True,
                    "game": sample_name,
                    "from": "C:\\SteamLibrary",
                    "to": "D:\\SteamLibrary",
                    "dest_library": "D:\\SteamLibrary",
                    "files": 42,
                    "size_gb": round((sample.get("size_bytes") or 1.2 * 1024**3) / 1024**3, 2),
                    "safety_steps": list(
                        {"/api/storage/move": MOVE_STEPS, "/api/storage/archive": ARCHIVE_STEPS}.get(path, RESTORE_ARCHIVE_STEPS)
                    ),
                },
            )
            return
        if path == "/api/sync/run":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "device_key": "demo-handheld",
                    "synced_at": "2026-12-21T18:00:00-05:00",
                    "sync_status": {"state": "synced", "label": "Synced (Preview Mode)"},
                },
            )
            return
        if path == "/api/storage/resume-sd-restore":
            raise SafetyViolationError("Preview Mode has no unfinished conversion.")
        if path == "/api/storage/migrate-sd-ntfs":
            letter = assert_safe_drive_letter(str(body.get("drive_letter") or body.get("drive") or "D"))
            if letter == "C":
                raise SafetyViolationError("Drive C: is the Windows system drive and can never be formatted.")
            expected_tok = f"FORMAT-{letter}-TO-NTFS"
            if not is_dry and str(body.get("confirm_token") or "").strip() != expected_tok:
                raise SafetyViolationError(f"Type {expected_tok} to allow {letter}: to be erased.")
            if body.get("async_job") and not is_dry:

                def _sample_conversion(rep: ProgressReporter) -> dict[str, Any]:
                    size = 4 * 1024**3
                    steps = (
                        ("stage1_backup", "Step 1 of 4: copying 42 files from the card to C:", 5, 30),
                        ("stage1_verify_parity", "Step 2 of 4: comparing the copies with the card", 30, 50),
                        ("stage2_format", f"Step 3 of 4: erasing {letter}: and formatting it as NTFS", 50, 55),
                        ("stage3_restore", "Step 4 of 4: putting your files back. Keep the charger plugged in", 55, 99),
                    )
                    for stage, message, start, end in steps:
                        for n in range(8):
                            if stage != "stage3_restore":
                                rep.raise_if_cancelled()
                            done = 0 if stage == "stage2_format" else size * n // 8
                            rep.update(pct=start + (end - start) * n / 8, stage=stage, message=message, bytes_done=done, bytes_total=size)
                            time.sleep(0.4)
                    rep.update(message=f"Preview Mode: this is where {letter}: would be ready. Nothing was erased.")
                    return {"ok": True, "preview": True}

                self._start_job("sd_ntfs_migrate", _sample_conversion)
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "dry_run": is_dry,
                    "drive_letter": letter,
                    "source_fs": "exFAT",
                    "target_fs": "NTFS",
                    "new_fs": "NTFS",
                    "used_files": 42,
                    "used_bytes": 4 * 1024**3,
                    "used_gib": 4.0,
                    "staging_drive": "C",
                    "staging_path": f"C:\\Users\\Player\\AllyCompanion\\sd_staging\\{letter}_to_ntfs_preview",
                    "requires_backup": True,
                    "can_proceed": True,
                    "required_confirm_token": expected_tok,
                    "safety_steps": [
                        f"Copies 42 files from the card to C:\\Users\\Player\\AllyCompanion\\sd_staging\\{letter}_to_ntfs_preview",
                        "Compares every copy with the card",
                        f"Erases {letter}: and formats it as NTFS",
                        "Copies your files back, compares them again, and then removes the backup",
                    ],
                },
            )
            return
        if path == "/api/storage/close-steam":
            self._send_json(HTTPStatus.OK, {"ok": True, "closed": True, "already_closed": True})
            return
        if path == "/api/storage/clean-caches":
            items = list(self.state.demo_leftovers)
            size = sum(int(it["bytes"]) for it in items)
            if not is_dry:
                self.state.demo_leftovers.clear()
            self._send_json(HTTPStatus.OK, {
                "ok": True, "dry_run": is_dry, "items": items, "reclaimable_bytes": size, "failed_count": 0,
                "removed_count": 0 if is_dry else len(items), "freed_bytes": 0 if is_dry else size,
            })
            return
        if path == "/api/mods/places":
            self._send_json(HTTPStatus.OK, self._choose_mod_place(body))
            return
        if path == "/api/mods/install-staged":
            stage_id = str(body.get("stage_id") or "").strip()
            chosen: dict[str, Any] = {}
            if "folder" in body:
                waiting = self.state.get_staged_mod(stage_id)
                if waiting is None:
                    raise SafetyViolationError("The mod file is no longer ready. Choose it again.")
                chosen = self._place_mod(body, waiting, dry_run=is_dry)
                if is_dry:
                    self._send_json(HTTPStatus.OK, chosen)
                    return
            staged = self.state.pop_staged_mod(stage_id)
            mod_name, count = "Sample mod", 2
            if staged is not None:
                mod_name, count = chosen.get("mod_name") or staged.stem, inspect_mod_archive(staged)["file_count"]
                parent = staged.parent
                staged.unlink(missing_ok=True)
                try:
                    parent.rmdir()
                except OSError:
                    pass
            rows = self.state.demo_mods.setdefault(str(body.get("adapter") or ""), [])
            place = {"placed": True, "folder": chosen["folder"], "file_count": count} if chosen else {}
            rows[:] = [m for m in rows if m["name"] != mod_name] + [{"name": mod_name, "enabled": True, "is_dir": True, **place}]
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "dry_run": False, "mod_name": mod_name, "installed_files": count},
            )
            return
        if path == "/api/mods/toggle":
            rows = self.state.demo_mods.get(str(body.get("adapter") or ""), [])
            action, wanted = str(body.get("action") or ""), str(body.get("mod_name") or "")
            for row in [m for m in rows if m["name"] == wanted]:
                if action == "remove" and not is_dry:
                    rows.remove(row)
                elif action in ("enable", "disable") and not is_dry:
                    row["enabled"] = action == "enable"
        if path in (
            "/api/mods/toggle",
            "/api/mods/rollback",
            "/api/mods/update-check",
            "/api/mods/patch-guard",
            "/api/mods/profile-save",
            "/api/mods/profile-apply",
            "/api/streaming/launch",
            "/api/emudeck/backup-saves",
            "/api/controller/backup",
            "/api/controller/restore",
        ):
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "dry_run": is_dry,
                    "app_id": str(body.get("app_id") or "demo"),
                    "current_buildid": "19402100",
                    "file_count": 3,
                    "restored_count": 3,
                    "files": 4,
                    "bytes": 8192,
                    "total_files": 3,
                    "total_bytes": 4096,
                    "backup_dir": "D:\\AllyCompanion",
                    "summary": "Preview Mode does not look for updates." if path == "/api/mods/update-check"
                    else "Preview Mode: nothing was changed.",
                },
            )
            return
        if path == "/api/capabilities/setup":
            cap_id = str(body.get("capability_id") or "").strip().lower()
            act_id = str(body.get("action_id") or "").strip().lower()
            params = body.get("params") if isinstance(body.get("params"), dict) else None
            if act_id == "register_nxm_bridge":
                # The real action changes which app this computer opens links with.
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "message": "Preview Mode does not change this. Connect your handheld to turn links on."},
                )
                return
            if act_id == "probe_sunshine_host":
                # The real check opens a connection to whatever address was typed.
                self._send_json(
                    HTTPStatus.OK,
                    {"ok": True, "message": "Preview Mode does not look for your PC. Connect your handheld to check it."},
                )
                return
            eff_cfg = self._effective_capabilities_config()
            with self.state._config_lock:
                cfg = self.state.config
                try:
                    out = run_capability_setup_action(
                        None,
                        eff_cfg,
                        capability_id=cap_id,
                        action_id=act_id,
                        params=params,
                    )
                    changed = eff_cfg if isinstance(eff_cfg, dict) else vars(eff_cfg)
                    for name in (
                        "hidden_features", "enabled_features", "custom_emulation_root", "pc_streaming_host",
                        "mobile_enabled", "nxm_handler_registered", "custom_mod_targets",
                    ):
                        setattr(cfg, name, changed[name])
                    caps_now = inspect_capabilities(None, eff_cfg, snapshot=_demo_snapshot())
                    if cap_id in caps_now["capabilities"]:
                        out["updated_capability"] = caps_now["capabilities"][cap_id]
                except NeedsHandheldError:
                    caps = inspect_capabilities(None, eff_cfg, snapshot=_demo_snapshot())
                    out = {
                        "ok": True,
                        "capability_id": cap_id,
                        "action_id": act_id,
                        "message": "Preview Mode: nothing was installed.",
                        "next_step": "Connect a handheld to set this up for real.",
                        "updated_capability": caps["capabilities"][cap_id],
                    }
            if cap_id == "phone_companion" and act_id == "disable_phone_companion":
                self.state.stop_mobile_tls_server()
            self.state.invalidate_cache()
            self._send_json(HTTPStatus.OK, out)
            return
        if path == "/api/startup/toggle":
            name = str(body.get("name") or "").strip()
            if not name:
                raise SafetyViolationError("Startup item name cannot be empty.")
            if is_protected_startup_entry(name):
                raise SafetyViolationError(
                    f"{name} belongs to hardware, security or the connection, so it can't be changed here."
                )
            if "enabled" not in body or not isinstance(body.get("enabled"), bool):
                raise ValueError("'enabled' boolean is required.")
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "name": name, "enabled": bool(body["enabled"]), "backup_created": True},
            )
            return
        if path == "/api/startup/restore":
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "restored_count": 1, "deleted_count": 0, "restored_values": ["EpicGamesLauncher"]},
            )
            return
        if path == "/api/rescue/close":
            raw_pid = body.get("pid")
            if isinstance(raw_pid, bool) or raw_pid is None:
                raise ValueError("Valid integer 'pid' is required.")
            pid_val = int(raw_pid)
            proc_name = str(body.get("process_name") or "").strip()
            blocked, reason = is_protected_process(
                pid=pid_val,
                process_name=proc_name,
                require_verified_path=False,
            )
            if blocked:
                raise SafetyViolationError(reason)
            force_val = bool(body.get("force", False))
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "closed": True,
                    "already_exited": False,
                    "forced": force_val,
                    "graceful_attempted": not force_val,
                    "method": "forced" if force_val else "graceful",
                    "pid": pid_val,
                    "process_name": proc_name,
                },
            )
            return
        if path == "/api/power/action":
            action = str(body.get("action") or "hibernate").strip().lower()
            if action not in POWER_ACTIONS:
                raise SafetyViolationError(
                    f"Unsupported power action {action!r}. Allowed: hibernate, sleep, restart."
                )
            if not is_dry and not bool(body.get("confirm_disconnect", False)):
                raise SafetyViolationError(
                    "confirm_disconnect=true is required before putting the handheld into sleep, hibernate, or restart."
                )
            active_lock = self.state.lock_manager.current_lock() if is_dry else None
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "dry_run": is_dry,
                    "dispatched": not is_dry,
                    "action": action,
                    "can_proceed": active_lock is None,
                    "active_lock": active_lock,
                    "will_disconnect": True,
                    "summary": (
                        f"Preview: put handheld into {action} so it stays safely powered down in a travel bag."
                        if is_dry
                        else f"Simulated {action} command in Preview Mode."
                    ),
                },
            )
            return
        if path == "/api/media/export":
            dest_path = _media_export_dest(body)
            wanted_ids = body.get("remote_paths")
            picked = [it for it in demo_captures() if not isinstance(wanted_ids, list) or it["media_id"] in wanted_ids]
            if body.get("background"):

                def _sample_worker(rep: ProgressReporter) -> dict[str, Any]:
                    for n in range(len(picked)):
                        rep.raise_if_cancelled()
                        rep.update(pct=100.0 * n / len(picked), message=f"Saved {n} of {len(picked)}")
                        time.sleep(0.4)
                    return {"ok": True, "preview": True}

                self._start_job("media.export", _sample_worker, needs_lock=False)
                return
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "preview": True,
                    "dest_dir": str(dest_path),
                    "exported_count": len(picked),
                    "skipped_count": 0,
                    "total_bytes_transferred": sum(it["size_bytes"] for it in picked),
                    "exported": [
                        {"media_id": it["media_id"], "filename": it["filename"],
                         "local_path": str(dest_path / it["game_name"] / it["filename"])}
                        for it in picked
                    ],
                    "skipped": [],
                },
            )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown API endpoint."})


def create_server(
    port: int = 8765,
    *,
    demo: bool = False,
    cfg: CompanionConfig | None = None,
    allow_port_fallback: bool = False,
    open_setup_wizard: bool = False,
    cache_ttl_seconds: float = 10.0,
    max_upload_bytes: int = DEFAULT_MAX_UPLOAD_BYTES,
    ssh_dir: Path | None = None,
    transport_override: HandheldTransport | None = None,
) -> tuple[ThreadingHTTPServer, ConsoleState]:
    """Create a localhost-only CompanionHTTPServer and ConsoleState."""
    state = ConsoleState(
        token=secrets.token_urlsafe(32),
        port=port,
        config=cfg or load_config(),
        demo_mode=demo,
        open_setup_wizard=open_setup_wizard,
        cache_ttl_seconds=cache_ttl_seconds,
        max_upload_bytes=max_upload_bytes,
        ssh_dir=ssh_dir,
        transport_override=transport_override,
    )
    try:
        server: ThreadingHTTPServer = CompanionHTTPServer(("127.0.0.1", port), AllyCompanionHandler)
    except OSError:
        if not allow_port_fallback or port == 0:
            state.cleanup()
            raise
        server = CompanionHTTPServer(("127.0.0.1", 0), AllyCompanionHandler)
    state.port = int(server.server_address[1])
    server.companion_state = state  # type: ignore[attr-defined]
    return server, state


def run_web_console(
    port: int = 8765,
    *,
    open_app: bool = False,
    demo: bool = False,
    setup_wizard: bool = False,
) -> int:
    """Launch the localhost Web Console and optionally open a standalone desktop window."""
    if open_app and not demo and not setup_wizard and show_running_app():
        return 0
    server, state = create_server(
        port=port,
        demo=demo,
        allow_port_fallback=True,
        open_setup_wizard=setup_wizard,
    )
    state.announce_launch_links = True
    if not demo:
        note_open_window()
        note_starting()
        state.auto_backups.start()
        state.playtime.follows_games = True
        own_program.renew_soon()
    url = state.mint_launch_url()
    print(f"Ally Companion is running on 127.0.0.1:{state.port} (this computer only). Press Ctrl+C to close.")
    if open_app:
        return launch_native_or_app_window(url, server=server)
    print(f"Open this one-time link: {url}", flush=True)

    def quit_app() -> None:
        end_program_soon()
        server.shutdown()

    state.quit_app = quit_app
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ally Companion local Web Console")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--app", action="store_true", help="Open in standalone app window and exit when closed")
    parser.add_argument("--demo", action="store_true", help="Run in safe preview mode with sample handheld data")
    parser.add_argument("--setup-wizard", action="store_true", help="Open the Setup Wizard on launch")
    args = parser.parse_args(argv)
    return run_web_console(
        port=args.port,
        open_app=args.app,
        demo=args.demo,
        setup_wizard=args.setup_wizard,
    )
