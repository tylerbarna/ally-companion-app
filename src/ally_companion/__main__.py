"""Command-line entry point for Ally Companion."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "ally_companion"

from .agent import (
    register_mobile_cli_subparsers,
    run_agent_cli,
    run_bridge_cli,
    run_devices_cli,
    run_pair_mobile_cli,
)
from .config import CompanionConfig, config_dir, load_config, save_config
from .device_lock import device_operation
from .features.auto_runs import before_mods, mods_in
from .features.battery import get_battery_and_sleep_diagnostics
from .features.capabilities import inspect_capabilities, run_capability_setup_action
from .features.cleaner import preview_or_clean_orphaned_caches
from .features.health import run_health_audit
from .features.media import export_media_to_local, list_handheld_media
from .features.mods import (
    discover_moddable_games,
    install_mod_via_transport,
    list_installed_mods,
    list_mod_backups,
    rollback_mod_backup_via_transport,
    stage_nxm_uri,
    toggle_or_remove_mod_via_transport,
)
from .features.mods.discovery import normalize_mod_adapter
from .features.mods.placed import choose_place, place_mod
from .features.presets import apply_preset
from .features.rescue import close_hung_application, list_closable_games_and_launchers
from .features.save_picker import load_scan
from .features.saves import (
    check_cloud_save_sync_health,
    list_save_snapshots,
    preview_or_restore_save_snapshot,
    run_save_backup,
)
from .features.sd_formatter import preview_or_migrate_sd_to_ntfs, preview_or_resume_sd_restore
from .features.startup import (
    list_user_startup_apps,
    restore_user_startup_defaults,
    set_user_startup_app_enabled,
)
from .features.storage import (
    list_installed_games,
    preview_or_archive_steam_game,
    preview_or_move_steam_game,
    preview_or_restore_archived_game,
)
from .features.travel import run_travel_readiness_check
from .locks import OperationLockedError, OperationLockManager
from .pairing_wizard import (
    DEFAULT_PAIR_PORT,
    DEFAULT_PAIR_TTL_SECONDS,
    run_pairing_window,
)
from .provisioning import deploy_local_app_to_handheld, inspect_handheld_local_app_status
from .python_mode import is_python_command, run_like_python
from .safety import SafetyViolationError
from .sync import (
    capture_shared_settings,
    diff_shared_settings,
    record_local_mutation,
    run_full_companion_sync,
)
from .transport import HandheldTransport, LocalWindowsTransport, SshTransport
from .update_helper import HELPER_ARGUMENT, finish_update, own_plan
from .web.server import run_web_console


def _build_transport(host: str, cfg: CompanionConfig | None = None) -> HandheldTransport:
    active_cfg = cfg or load_config()
    tx: HandheldTransport
    if host:
        tx = SshTransport(
            host=host,
            ssh_user=active_cfg.ssh_user,
            ssh_key=active_cfg.ssh_key,
            port=active_cfg.port,
        )
    elif active_cfg.resolved_mode() == "local_handheld":
        tx = LocalWindowsTransport()
    else:
        tx = SshTransport(
            host=active_cfg.host,
            ssh_user=active_cfg.ssh_user,
            ssh_key=active_cfg.ssh_key,
            port=active_cfg.port,
        )
    with contextlib.suppress(AttributeError, TypeError):
        tx._ally_custom_emulation_root = active_cfg.custom_emulation_root  # type: ignore[attr-defined]
    return tx


def _resolve_game_for_mods(
    transport: HandheldTransport,
    cfg: CompanionConfig,
    game_selector: str,
    install_dir: str,
    adapter: str,
) -> dict[str, Any]:
    if install_dir.strip():
        return {
            "id": game_selector or Path(install_dir).name,
            "name": game_selector or Path(install_dir).name,
            "install_dir": install_dir.strip(),
            "adapter": adapter or "generic",
        }
    discovered = discover_moddable_games(
        transport,
        user_excluded=cfg.excluded_games,
        preferred_data_root=cfg.data_root,
        custom_targets=cfg.custom_mod_targets,
    )
    needle = (game_selector or "").strip().lower()
    active = discovered.get("active") or []
    if not needle and active:
        return dict(active[0])
    for item in active:
        if str(item.get("id") or "").lower() == needle or str(item.get("name") or "").lower() == needle:
            return dict(item)
    for item in active:
        if needle in str(item.get("name") or "").lower():
            return dict(item)
    raise SafetyViolationError(
        f"Moddable game {game_selector!r} was not found. Run `ally-companion mods games` to view active games."
    )


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ally-companion",
        description="Safe local companion console for Windows gaming handhelds",
    )
    parser.add_argument("--host", default="", help="Optional remote handheld host or SSH alias")
    sub = parser.add_subparsers(dest="cmd")

    web_p = sub.add_parser("web", help="Launch the localhost Web Console")
    web_p.add_argument("--port", type=int, default=8765)
    web_p.add_argument("--app", action="store_true", help="Open in standalone app window")
    web_p.add_argument("--demo", action="store_true", help="Launch with sample handheld data")
    web_p.add_argument(
        "--setup-wizard",
        action="store_true",
        help="Open the Setup Wizard on startup",
    )

    sub.add_parser("doctor", help="Run read-only connection, hardware, security, and storage health check")

    pair_p = sub.add_parser(
        "pair-host",
        help="Start a temporary 5-minute 6-digit PIN pairing listener on this Windows handheld",
    )
    pair_p.add_argument("--port", type=int, default=DEFAULT_PAIR_PORT)
    pair_p.add_argument("--timeout", type=int, default=DEFAULT_PAIR_TTL_SECONDS)
    pair_p.add_argument("--bind", default="0.0.0.0")
    pair_p.add_argument("--keep-going", action="store_true", help="Offer a new PIN when one has run out")

    save_p = sub.add_parser("backup-saves", help="Preview, back up, list, or restore game save snapshots")
    save_p.add_argument("--apply", action="store_true", help="Write backup or restore (defaults to preview)")
    save_p.add_argument("--list", action="store_true", help="List saved snapshots")
    save_p.add_argument("--restore", default="", metavar="SNAPSHOT_ID", help="Preview or restore a snapshot")
    save_p.add_argument("--cloud-check", action="store_true", help="Run read-only Steam/Xbox cloud sync check")

    storage_p = sub.add_parser("storage", help="List games, move or archive Steam titles, and clean orphaned caches")
    storage_sub = storage_p.add_subparsers(dest="storage_cmd", required=True)
    storage_sub.add_parser("list", help="List installed games across Steam, Xbox, Epic, GOG, and Cold Archive")

    st_move = storage_sub.add_parser("move", help="Preview or move a Steam game to another drive")
    st_move.add_argument("appid")
    st_move.add_argument("dest_drive")
    st_move.add_argument("--apply", action="store_true")

    st_arch = storage_sub.add_parser("archive", help="Preview or cold-archive an active Steam game")
    st_arch.add_argument("appid")
    st_arch.add_argument("archive_drive")
    st_arch.add_argument("--apply", action="store_true")

    st_rest = storage_sub.add_parser("restore", help="Preview or restore a cold-archived Steam game")
    st_rest.add_argument("appid")
    st_rest.add_argument("--dest-drive", default="C")
    st_rest.add_argument("--apply", action="store_true")

    st_clean = storage_sub.add_parser(
        "clean-caches",
        help="Preview or clean uninstalled Steam shadercache AppIDs and expired .ally_staging folders",
    )
    st_clean.add_argument("--apply", action="store_true")

    st_ntfs = storage_sub.add_parser(
        "migrate-sd-ntfs",
        help="Preview or convert an exFAT/FAT32 microSD card to NTFS with parity-verified auto-backup & restore",
    )
    st_ntfs.add_argument("drive_letter", nargs="?", default="D", help="Target secondary drive letter (default D)")
    st_ntfs.add_argument("--staging-drive", default="", help="Optional staging drive letter override")
    st_ntfs.add_argument("--label", default="", help="Optional NTFS volume label")
    st_ntfs.add_argument("--confirm-token", default="", help="Required on --apply (e.g. FORMAT-D-TO-NTFS)")
    st_ntfs.add_argument("--keep-staging-backup", action="store_true")
    st_ntfs.add_argument("--apply", action="store_true")

    st_resume = storage_sub.add_parser(
        "resume-sd-restore",
        help="Preview or finish copying a verified backup onto a card whose NTFS migration was interrupted",
    )
    st_resume.add_argument("--drive-letter", required=True)
    st_resume.add_argument("--staging-path", default="", help="Backup folder to use (default: the newest)")
    st_resume.add_argument("--keep-staging-backup", action="store_true")
    st_resume.add_argument("--apply", action="store_true")

    sync_p = sub.add_parser(
        "sync",
        help="Synchronize preferences, custom mod targets, and optional save snapshots with the handheld",
    )
    sync_p.add_argument(
        "--mirror-saves",
        action="store_true",
        help="Also mirror SHA-256 verified save snapshots bidirectionally",
    )

    deploy_p = sub.add_parser(
        "deploy-handheld",
        help="Install or update local-mode Ally Companion and Start Menu shortcut on the paired handheld",
    )
    deploy_p.add_argument("--no-shortcuts", action="store_true", help="Skip Start Menu and Desktop shortcut creation")
    deploy_p.add_argument("--status", action="store_true", help="Inspect current handheld local app version only")

    mods_p = sub.add_parser("mods", help="Discover moddable games, install archives, toggle mods, or roll back")
    mods_sub = mods_p.add_subparsers(dest="mods_cmd", required=True)
    mods_sub.add_parser("games", help="List discovered moddable games and anti-cheat locked titles")

    m_list = mods_sub.add_parser("list", help="List installed and disabled mods for a game")
    m_list.add_argument("--game", default="", help="Game name or Steam AppID")
    m_list.add_argument("--install-dir", default="")
    m_list.add_argument("--adapter", default="")
    m_list.add_argument("--backups", action="store_true", help="List recorded mod rollback manifests instead")

    m_inst = mods_sub.add_parser("install", help="Preview or install a .zip or .7z mod archive")
    m_inst.add_argument("archive")
    m_inst.add_argument("--game", default="")
    m_inst.add_argument("--install-dir", default="")
    m_inst.add_argument("--adapter", default="")
    m_inst.add_argument("--folder", help="For a game without rules in this app: the folder in the game for the mod's files, or . for its main folder")
    own = m_inst.add_mutually_exclusive_group()
    own.add_argument("--own-folder", dest="own_folder", action="store_true", default=None, help="Keep the mod's files together in a folder of their own")
    own.add_argument("--no-own-folder", dest="own_folder", action="store_false", help="Leave out the one folder that holds everything in the mod file")
    m_inst.add_argument("--accept-anti-cheat", action="store_true", help="Add it even if the game is known to use anti-cheat protection")
    m_inst.add_argument("--apply", action="store_true")

    m_tog = mods_sub.add_parser("toggle", help="Enable or disable an installed mod")
    m_tog.add_argument("mod_name")
    m_tog.add_argument("--action", choices=("enable", "disable", "auto"), default="auto")
    m_tog.add_argument("--game", default="")
    m_tog.add_argument("--install-dir", default="")
    m_tog.add_argument("--adapter", default="")

    m_rem = mods_sub.add_parser("remove", help="Preview or remove a mod with automatic rollback backup")
    m_rem.add_argument("mod_name")
    m_rem.add_argument("--game", default="")
    m_rem.add_argument("--install-dir", default="")
    m_rem.add_argument("--adapter", default="")
    m_rem.add_argument("--apply", action="store_true")

    m_rb = mods_sub.add_parser("rollback", help="Preview or restore files from a mod rollback manifest")
    m_rb.add_argument("backup_id")
    m_rb.add_argument("--apply", action="store_true")
    for changes in (m_inst, m_tog, m_rem, m_rb):
        changes.add_argument("--without-backup", action="store_true", help="Go on even if the saves cannot be backed up first")

    preset_p = sub.add_parser("preset", help="Preview or apply an opt-in reversible handheld power preset")
    preset_p.add_argument("preset_id")
    preset_p.add_argument("--apply", action="store_true", help="Apply setting (defaults to preview)")

    sub.add_parser("battery", help="Run read-only battery capacity, wear, and bag-safe sleep/wake diagnostics")

    startup_p = sub.add_parser(
        "startup",
        help="List, enable, disable, or restore user sign-in startup apps (HKCU StartupApproved\\Run only)",
    )
    startup_sub = startup_p.add_subparsers(dest="startup_cmd", required=True)
    startup_sub.add_parser("list", help="List user sign-in startup applications and trim recommendations")
    st_en = startup_sub.add_parser("enable", help="Enable a user startup application")
    st_en.add_argument("name")
    st_dis = startup_sub.add_parser("disable", help="Disable a user startup application")
    st_dis.add_argument("name")
    startup_sub.add_parser("restore", help="Restore user startup baseline from byte-exact backup")

    rescue_p = sub.add_parser(
        "rescue",
        help="List user-session games/launchers or close an unresponsive application safely",
    )
    rescue_sub = rescue_p.add_subparsers(dest="rescue_cmd", required=True)
    rescue_sub.add_parser("list", help="List closable user-session games and launchers")
    rs_close = rescue_sub.add_parser("close", help="Close a hung user-session game or launcher")
    rs_close.add_argument("pid", type=int)
    rs_close.add_argument("process_name")
    rs_close.add_argument("--force", action="store_true", help="Skip graceful CloseMainWindow wait")

    media_p = sub.add_parser("media", help="List or export Steam screenshots, Windows captures, and Game Bar clips")
    media_sub = media_p.add_subparsers(dest="media_cmd", required=True)
    md_list = media_sub.add_parser("list", help="List discovered screenshots and video clips")
    md_list.add_argument("--limit", type=int, default=60)
    md_list.add_argument("--kind", choices=("all", "screenshot", "clip"), default="all")
    md_exp = media_sub.add_parser("export", help="Export captures to a local directory with SHA-256 verification")
    md_exp.add_argument("--dest", default="", help=(
            "Destination inside Pictures, Videos, Movies, Downloads, Documents, or the configured data folder "
            "(default ~/Pictures/Ally Companion Captures)"
        ),
    )
    md_exp.add_argument("--latest", type=int, default=20, help="Number of newest captures to export")
    md_exp.add_argument("--path", action="append", default=None, help="Explicit media_id or remote path to export")

    sub.add_parser("travel-check", help="Run 6-point pre-travel battery, wake, storage, Steam offline, and save check")

    feat_p = sub.add_parser("feature-setup", help="Inspect optional capability readiness or run a setup action")
    feat_p.add_argument("capability_id", nargs="?", default="status", help="Capability ID or 'status'")
    feat_p.add_argument("action_id", nargs="?", default="", help="Allowlisted setup action ID")
    feat_p.add_argument(
        "--param",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Optional key=value parameter for the setup action",
    )
    feat_p.add_argument("--params-json", default="", help="Optional JSON object of setup parameters")

    nxm_p = sub.add_parser(
        "nxm",
        help="Validate and stage a Nexus Mods browser nxm:// download link",
    )
    nxm_p.add_argument(
        "uri",
        help="Nexus Mods URI (nxm://<domain>/mods/<mod_id>/files/<file_id>)",
    )
    nxm_p.add_argument("--show", action="store_true", help="Then bring the app to the front, or open it")

    mac_app_p = sub.add_parser(
        "install-mac-app",
        help="Build and install standalone 'Ally Companion.app' on macOS (default: ~/Applications)",
    )
    mac_app_p.add_argument(
        "--output",
        default="~/Applications",
        help="Target Applications directory (default: ~/Applications)",
    )
    mac_app_p.add_argument("--plain-text", action="store_true", help="Print short messages instead of JSON")
    sub.add_parser("prepare-mac-app", help="Offer the parts a downloaded Mac app needs (the app runs this itself)")

    update_p = sub.add_parser("update-check", help="Turn the daily look for a new version on or off")
    update_p.add_argument("state", choices=("on", "off"))

    register_mobile_cli_subparsers(sub)

    return parser


def _mutating_operation(args: argparse.Namespace) -> str:
    """Name the operation when a command changes the handheld or shared files, else return an empty string."""
    sub = str(
        getattr(args, f"{str(args.cmd).replace('-', '_')}_cmd", "") or ""
    )
    if getattr(args, "apply", False):
        return f"cli.{args.cmd}.{sub}".rstrip(".")
    always = (
        (args.cmd == "mods" and sub == "toggle")
        or (args.cmd == "startup" and sub != "list")
        or (args.cmd == "rescue" and sub == "close")
        or (args.cmd == "media" and sub == "export")
        or (args.cmd == "deploy-handheld" and not args.status)
        or (args.cmd == "feature-setup" and bool(args.action_id))
        or args.cmd == "sync"
    )
    return f"cli.{args.cmd}.{sub}".rstrip(".") if always else ""


def main(argv: list[str] | None = None) -> int:
    # Set when the app is opened from PowerShell 7. Windows' own PowerShell, which the app uses, would then look for its
    # commands among the newer ones and fail to load them. Without it, it finds its own.
    os.environ.pop("PSModulePath", None)
    try:
        return _main(argv)
    except OperationLockedError as exc:
        print(json.dumps({"ok": False, "error": str(exc), **exc.to_dict()}, indent=2), file=sys.stderr)
        return 1


def _main(argv: list[str] | None = None) -> int:
    eff_argv = list(sys.argv[1:] if argv is None else argv)
    if eff_argv == ["--internal-exec-stdin"]:
        eff_argv = ["-I", "-"]
    if is_python_command(eff_argv):
        return run_like_python(eff_argv)

    if eff_argv == [HELPER_ARGUMENT]:
        return finish_update(own_plan())

    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if args.cmd in (None, "web"):
        # Default to --app window when launched as a frozen desktop binary with no arguments.
        default_app = bool(getattr(sys, "frozen", False)) and args.cmd is None
        return run_web_console(
            port=getattr(args, "port", 8765),
            open_app=getattr(args, "app", False) or default_app,
            demo=getattr(args, "demo", False),
            setup_wizard=getattr(args, "setup_wizard", False),
        )

    cfg = load_config()

    if args.cmd == "agent":
        return run_agent_cli(args, cfg=cfg)
    if args.cmd == "bridge":
        return run_bridge_cli(args, cfg=cfg)
    if args.cmd == "pair-mobile":
        return run_pair_mobile_cli(args, cfg=cfg)
    if args.cmd == "devices":
        return run_devices_cli(args)
    if args.cmd == "update-check":  # the Windows installer runs this when its box is not ticked
        cfg = load_config()
        cfg.update_check_enabled = args.state == "on"
        save_config(cfg)
        print(f"The daily look for a new version is {args.state}.")
        return 0
    if args.cmd == "prepare-mac-app":
        from .macos_app import prepare_first_start

        return 0 if prepare_first_start() else 1

    if args.cmd == "install-mac-app":
        from .macos_app import install_mac_app

        raw_out = str(args.output or "~/Applications").strip()
        if "\x00" in raw_out or ".." in Path(raw_out).parts:
            print(
                json.dumps({"ok": False, "error": f"Invalid output directory: {raw_out!r}"}, indent=2),
                file=sys.stderr,
            )
            return 1
        target_out = Path(raw_out).expanduser()
        is_std_apps = target_out.resolve() in (
            (Path.home() / "Applications").resolve(),
            Path("/Applications").resolve(),
        )
        real_install = sys.platform == "darwin" and is_std_apps
        if not args.plain_text:
            print(json.dumps(install_mac_app(target_out, register=real_install, own_window=real_install), indent=2))
            return 0
        try:
            mac_out = install_mac_app(
                target_out, register=real_install, own_window=real_install, say=lambda text: print(text, flush=True)
            )
        except OSError as exc:
            print(f"Ally Companion could not be installed: {exc.strerror or exc} ({exc.filename or target_out})")
            return 1
        print(f"\n{mac_out['message']}")
        return 0

    if args.cmd == "nxm":
        try:
            nxm_out = stage_nxm_uri(args.uri, queue_dir=config_dir())
            print(json.dumps(nxm_out, indent=2))
            if args.show:
                from .web.native_window import show_or_open_app

                show_or_open_app()
            return 0
        except SafetyViolationError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, indent=2), file=sys.stderr)
            return 1

    if args.cmd == "pair-host":
        return run_pairing_window(
            bind_host=args.bind, port=args.port, ttl_seconds=args.timeout, keep_going=args.keep_going
        )

    operation = _mutating_operation(args)
    lock_ctx = (
        OperationLockManager().acquire(operation, holder="cli") if operation else contextlib.nullcontext()
    )
    with lock_ctx:
        return _run_transport_command(args, cfg, _build_transport(args.host, cfg))


def _run_transport_command(args: argparse.Namespace, cfg: CompanionConfig, transport: HandheldTransport) -> int:
    try:
        if args.cmd == "doctor":
            probe = transport.probe()
            if not probe.get("ok"):
                print(json.dumps({"connection": probe}, indent=2))
                return 1
            print(
                json.dumps(
                    {
                        "connection": probe,
                        **run_health_audit(transport, preferred_data_root=cfg.data_root),
                    },
                    indent=2,
                )
            )
            return 0

        if args.cmd == "backup-saves":
            if args.cloud_check:
                out = check_cloud_save_sync_health(transport, preferred_data_root=cfg.data_root)
            elif args.list:
                out = list_save_snapshots(transport, preferred_data_root=cfg.data_root)
            elif args.restore:
                out = preview_or_restore_save_snapshot(
                    transport,
                    snapshot_id=args.restore,
                    dry_run=not args.apply,
                    preferred_data_root=cfg.data_root,
                )
            else:
                out = run_save_backup(
                    transport,
                    dry_run=not args.apply,
                    preferred_data_root=cfg.data_root,
                )
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok", True) else 1

        if args.cmd == "storage":
            if args.storage_cmd == "list":
                out = list_installed_games(transport, preferred_data_root=cfg.data_root)
            elif args.storage_cmd == "move":
                out = preview_or_move_steam_game(
                    transport,
                    appid=args.appid,
                    dest_drive_letter=args.dest_drive,
                    dry_run=not args.apply,
                    preferred_data_root=cfg.data_root,
                )
            elif args.storage_cmd == "archive":
                out = preview_or_archive_steam_game(
                    transport,
                    appid=args.appid,
                    archive_drive_letter=args.archive_drive,
                    dry_run=not args.apply,
                    preferred_data_root=cfg.data_root,
                )
            elif args.storage_cmd == "restore":
                out = preview_or_restore_archived_game(
                    transport,
                    appid=args.appid,
                    dest_drive_letter=args.dest_drive,
                    dry_run=not args.apply,
                    preferred_data_root=cfg.data_root,
                )
            elif args.storage_cmd == "migrate-sd-ntfs":
                out = preview_or_migrate_sd_to_ntfs(
                    transport,
                    drive_letter=args.drive_letter,
                    dry_run=not args.apply,
                    confirm_token=args.confirm_token,
                    staging_drive_letter=args.staging_drive,
                    new_volume_label=args.label,
                    keep_staging_backup=args.keep_staging_backup,
                )
            elif args.storage_cmd == "resume-sd-restore":
                out = preview_or_resume_sd_restore(
                    transport,
                    drive_letter=args.drive_letter,
                    staging_path=args.staging_path,
                    dry_run=not args.apply,
                    keep_staging_backup=args.keep_staging_backup,
                )
            else:
                out = preview_or_clean_orphaned_caches(
                    transport,
                    dry_run=not args.apply,
                    preferred_data_root=cfg.data_root,
                )
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok", True) else 1

        if args.cmd == "sync":
            out = run_full_companion_sync(
                transport,
                cfg=cfg,
                include_saves=bool(args.mirror_saves),
            )
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok", True) else 1

        if args.cmd == "deploy-handheld":
            if args.status:
                out = inspect_handheld_local_app_status(transport)
            else:
                out = deploy_local_app_to_handheld(
                    transport,
                    create_shortcuts=not bool(args.no_shortcuts),
                )
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok", True) else 1

        if args.cmd == "mods":
            if args.mods_cmd == "games":
                out = discover_moddable_games(
                    transport,
                    user_excluded=cfg.excluded_games,
                    preferred_data_root=cfg.data_root,
                    custom_targets=cfg.custom_mod_targets,
                )
                print(json.dumps(out, indent=2))
                return 0
            if args.mods_cmd == "list" and args.backups:
                print(json.dumps(list_mod_backups(transport, preferred_data_root=cfg.data_root), indent=2))
                return 0
            def back_up_first(name: str, folder: str = "", adapter: str = "generic") -> None:
                """Back up the game's saves before its mods change, if that is turned on for this handheld."""
                if args.without_backup:
                    return
                before_mods(
                    transport, name, mods=lambda: mods_in(transport, folder, adapter) if folder else None,
                    preferred_data_root=cfg.data_root, custom_emulation_root=cfg.custom_emulation_root or None,
                    known_names=[g["name"] for g in (load_scan(cfg)["scan"] or {}).get("games") or []],
                    lock=lambda: device_operation(transport, "saves.auto"),
                )

            if args.mods_cmd == "rollback":
                if args.apply:
                    listed = list_mod_backups(transport, preferred_data_root=cfg.data_root).get("backups") or []
                    back_up_first(next((str(b.get("game_name") or "") for b in listed if b.get("backup_id") == args.backup_id), ""))
                out = rollback_mod_backup_via_transport(
                    transport,
                    backup_id=args.backup_id,
                    dry_run=not args.apply,
                    preferred_data_root=cfg.data_root,
                )
                print(json.dumps(out, indent=2))
                return 0

            game = _resolve_game_for_mods(
                transport,
                cfg,
                getattr(args, "game", ""),
                getattr(args, "install_dir", ""),
                getattr(args, "adapter", ""),
            )
            eff_adapter = getattr(args, "adapter", "") or str(game.get("adapter") or "generic")
            inst_dir = str(game.get("install_dir") or "")
            only_asks = args.mods_cmd == "install" and args.folder is None and normalize_mod_adapter(eff_adapter) == "generic"
            if args.mods_cmd == "toggle" or (args.mods_cmd in ("install", "remove") and args.apply and not only_asks):
                back_up_first(str(game.get("name") or ""), inst_dir, eff_adapter)

            if args.mods_cmd == "list":
                out = list_installed_mods(transport, install_dir=inst_dir, adapter=eff_adapter)
            elif args.mods_cmd == "install" and normalize_mod_adapter(eff_adapter) == "generic":
                about = {"game_id": str(game.get("id") or ""), "game_name": str(game.get("name") or "Game"), "install_dir": inst_dir}
                if args.folder is None:
                    out = choose_place(transport, args.archive, **about)
                    if args.apply:
                        likely = ", ".join(s["folder"] or "." for s in out["suggestions"]) or "none"
                        raise SafetyViolationError(f"Choose where the files go with --folder. Likely folders: {likely}. Nothing was changed.")
                else:
                    out = place_mod(
                        transport, args.archive, **about, folder=args.folder, own_folder=args.own_folder, dry_run=not args.apply,
                        accept_anti_cheat=args.accept_anti_cheat, preferred_data_root=cfg.data_root,
                    )
            elif args.mods_cmd == "install":
                out = install_mod_via_transport(
                    transport,
                    args.archive,
                    game_id=str(game.get("id") or ""),
                    game_name=str(game.get("name") or "Game"),
                    install_dir=inst_dir,
                    adapter=eff_adapter,
                    dry_run=not args.apply,
                    preferred_data_root=cfg.data_root,
                )
            elif args.mods_cmd == "toggle":
                act = args.action
                if act == "auto":
                    cur_mods = list_installed_mods(transport, install_dir=inst_dir, adapter=eff_adapter)
                    matched = next(
                        (m for m in (cur_mods.get("mods") or []) if m.get("name") == args.mod_name),
                        None,
                    )
                    act = "disable" if (matched and matched.get("enabled")) else "enable"
                out = toggle_or_remove_mod_via_transport(
                    transport,
                    game_name=str(game.get("name") or "Game"),
                    install_dir=inst_dir,
                    adapter=eff_adapter,
                    mod_name=args.mod_name,
                    action=act,
                    dry_run=False,
                    preferred_data_root=cfg.data_root,
                )
            else:
                out = toggle_or_remove_mod_via_transport(
                    transport,
                    game_name=str(game.get("name") or "Game"),
                    install_dir=inst_dir,
                    adapter=eff_adapter,
                    mod_name=args.mod_name,
                    action="remove",
                    dry_run=not args.apply,
                    preferred_data_root=cfg.data_root,
                )
            print(json.dumps(out, indent=2))
            return 0

        if args.cmd == "preset":
            print(json.dumps(apply_preset(transport, args.preset_id, dry_run=not args.apply), indent=2))
            return 0

        if args.cmd == "battery":
            out = get_battery_and_sleep_diagnostics(transport)
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok", True) else 1

        if args.cmd == "startup":
            if args.startup_cmd == "list":
                out = list_user_startup_apps(transport)
            elif args.startup_cmd == "enable":
                out = set_user_startup_app_enabled(
                    transport,
                    name=args.name,
                    enabled=True,
                    backup_dir=config_dir(),
                )
            elif args.startup_cmd == "disable":
                out = set_user_startup_app_enabled(
                    transport,
                    name=args.name,
                    enabled=False,
                    backup_dir=config_dir(),
                )
            else:
                out = restore_user_startup_defaults(transport, backup_dir=config_dir())
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok", True) else 1

        if args.cmd == "rescue":
            if args.rescue_cmd == "list":
                out = list_closable_games_and_launchers(transport)
            else:
                out = close_hung_application(
                    transport,
                    pid=args.pid,
                    process_name=args.process_name,
                    force=bool(args.force),
                )
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok", True) else 1

        if args.cmd == "media":
            if args.media_cmd == "list":
                out = list_handheld_media(
                    transport,
                    limit=args.limit,
                    kind=args.kind,
                    include_remote_paths=False,
                )
            else:
                dest_dir = (
                    Path(args.dest).expanduser()
                    if str(args.dest or "").strip()
                    else (Path.home() / "Pictures" / "Ally Companion Captures")
                )
                out = export_media_to_local(
                    transport,
                    dest_dir=dest_dir,
                    remote_paths=args.path if args.path else None,
                    latest_count=args.latest,
                )
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok", True) else 1

        if args.cmd == "travel-check":
            out = run_travel_readiness_check(transport, cfg)
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok", True) else 1

        if args.cmd == "feature-setup":
            if not args.action_id and args.capability_id in ("", "status"):
                out = inspect_capabilities(transport, cfg)
                print(json.dumps(out, indent=2))
                return 0
            if not args.action_id:
                raise SafetyViolationError(
                    "Provide both <capability_id> and <action_id>, or run `ally-companion feature-setup status`."
                )
            params_dict: dict[str, Any] = {}
            if args.params_json.strip():
                try:
                    parsed_p = json.loads(args.params_json)
                except json.JSONDecodeError as exc:
                    raise SafetyViolationError(f"Invalid --params-json payload: {exc}") from exc
                if not isinstance(parsed_p, dict):
                    raise SafetyViolationError("--params-json must decode to a JSON object.")
                params_dict.update(parsed_p)
            for kv in args.param or []:
                if "=" not in kv:
                    raise SafetyViolationError(f"Invalid --param {kv!r}; expected KEY=VALUE.")
                k_raw, v_raw = kv.split("=", 1)
                k_clean = k_raw.strip()
                v_clean: Any = v_raw.strip()
                if v_clean.lower() in ("true", "false"):
                    v_clean = v_clean.lower() == "true"
                params_dict[k_clean] = v_clean

            shared_before = capture_shared_settings(cfg)
            out = run_capability_setup_action(
                transport,
                cfg,
                capability_id=args.capability_id,
                action_id=args.action_id,
                params=params_dict or None,
            )
            # Compared first, because saving takes over what another program changed meanwhile.
            shared_diff, upserted_targets = diff_shared_settings(cfg, shared_before)
            save_config(cfg)
            if shared_diff or upserted_targets:
                record_local_mutation(
                    cfg,
                    shared_settings_changes=shared_diff or None,
                    custom_target_upserts=upserted_targets or None,
                    activity_action=f"capability_setup:{args.capability_id}.{args.action_id}",
                    activity_summary=str(out.get("message") or f"Configured {args.capability_id}"),
                )
            print(json.dumps(out, indent=2))
            return 0 if out.get("ok", True) else 1
    except SafetyViolationError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, indent=2), file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
