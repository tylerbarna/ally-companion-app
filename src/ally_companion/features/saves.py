"""Versioned game save backups, 1-click safety-backed restores, and read-only cloud sync diagnostics."""

from __future__ import annotations

import contextlib
import json
import re
from datetime import datetime
from typing import Any

from ..device_lock import device_operation
from ..discovery.paths import discover_environment
from ..discovery.services import SERVICE_STATE_REMOTE_SNIPPET
from ..safety import (
    REMOTE_WIN_LONG_PATH_PREAMBLE,
    SafetyViolationError,
    assert_remote_answer,
    assert_safe_windows_target,
    join_remote_target_path,
    json_int,
    lost_connection,
    parse_remote_json_result,
    validate_single_folder_name,
)
from ..transport.base import HandheldTransport
from .emudeck import (
    REMOTE_SAVE_COPY_SNIPPET,
    SAVE_BACKUP_TIMEOUT_SECONDS,
    describe_incomplete_backup,
    linked_items_warning,
)

KNOWN_GAME_AND_EMULATOR_PROCESSES = frozenset({
    "stardew valley",
    "stardewmoddingapi",
    "cyberpunk2077",
    "balatro",
    "celeste",
    "hollow_knight",
    "bg3",
    "bg3_dx11",
    "eldenring",
    "hades",
    "hades2",
    "retroarch",
    "emulationstation",
    "es-de",
    "ryujinx",
    "eden",
    "yuzu",
    "cemu",
    "dolphin",
    "pcsx2",
    "pcsx2-qt",
    "rpcs3",
    "ppsspp",
    "ppssppwindows64",
    "duckstation-qt-x64-releaseltcg",
    "xemu",
    "vita3k",
    "citra-qt",
    "azahar",
    "melonds",
})

# Emulator builds add suffixes (pcsx2-qtx64-avx2, xenia_canary), so these match by prefix.
EMULATOR_PROCESS_PREFIXES = (
    "azahar",
    "cemu",
    "citra",
    "citron",
    "desmume",
    "dolphin",
    "duckstation",
    "flycast",
    "lime3ds",
    "melonds",
    "mgba",
    "pcsx2",
    "ppsspp",
    "retroarch",
    "rpcs3",
    "ryujinx",
    "shadps4",
    "sudachi",
    "suyu",
    "torzu",
    "vita3k",
    "xemu",
    "xenia",
    "yuzu",
)

# Utilities installed through game stores that never own game saves.
_STORE_UTILITY_PROCESSES = ("wallpaper32", "wallpaper64", "wallpaperservice32", "losslessscaling")

# Prints every process name, then "game:<name>" for programs that run from a game store folder. Windows hides
# the path of programs running as administrator, so those are only recognized by name. Unreal Engine games end
# in "-Win64-Shipping".
_RUNNING_PROCESS_QUERY = (
    "$p = Get-Process -ErrorAction SilentlyContinue; "
    "($p | Select-Object -ExpandProperty ProcessName) -join ','; "
    "($p | Where-Object { $_.Path -match "
    "'\\\\(steamapps\\\\common|XboxGames|Epic Games|GOG Games|GOG Galaxy\\\\Games)\\\\' -and "
    "$_.Path -notmatch '\\\\Epic Games\\\\Launcher\\\\' } | "
    "ForEach-Object { 'game:' + $_.ProcessName }) -join ','"
)


def _parse_running_processes(output: str) -> tuple[set[str], list[str]]:
    """Return ``(all process names, names that must be closed before saves are replaced)``."""
    names: set[str] = set()
    blocking: set[str] = set()
    for token in re.split(r"[,\r\n]+", output or ""):
        clean = token.strip().lower()
        from_game_folder = clean.startswith("game:")
        name = clean.removeprefix("game:").removesuffix(".exe")
        if not name:
            continue
        names.add(name)
        if (
            name in KNOWN_GAME_AND_EMULATOR_PROCESSES
            or name.startswith(EMULATOR_PROCESS_PREFIXES)
            or name.endswith("-shipping")
            or (from_game_folder and name not in _STORE_UTILITY_PROCESSES)
        ):
            blocking.add(name)
    return names, sorted(blocking)


def _saves_backup_dir(backup_root: str) -> str:
    cleaned = (backup_root or "").strip()
    if not cleaned:
        return ""
    safe_root = assert_safe_windows_target(cleaned)
    return assert_safe_windows_target(join_remote_target_path(safe_root, "Saves"))


def parse_ludusavi_api_output(raw_text: str) -> dict[str, Any]:
    """Parse Ludusavi ``--api`` JSON output into a structured ``games_summary`` dictionary."""
    empty: dict[str, Any] = {
        "total_games": 0,
        "total_bytes": 0,
        "games": [],
        "registry_games": [],
        "some_games_failed": False,
    }
    cleaned = (raw_text or "").strip()
    if not cleaned:
        return dict(empty)
    try:
        parsed = json.loads(cleaned)
    except json.JSONDecodeError:
        return dict(empty)
    if not isinstance(parsed, dict):
        return dict(empty)

    raw_games = parsed.get("games") if isinstance(parsed.get("games"), dict) else {}
    games_list: list[dict[str, Any]] = []
    registry_games: list[str] = []
    for gname, ginfo in raw_games.items():
        if not isinstance(ginfo, dict):
            continue
        decision = str(ginfo.get("decision") or "")
        files_obj = ginfo.get("files") if isinstance(ginfo.get("files"), dict) else {}
        file_count = len(files_obj)
        game_bytes = sum(
            max(0, int(fmeta.get("bytes") or 0))
            for fmeta in files_obj.values()
            if isinstance(fmeta, dict)
        )
        if decision.lower() == "ignored" and file_count == 0 and game_bytes == 0:
            continue
        games_list.append({
            "name": str(gname),
            "bytes": game_bytes,
            "files": file_count,
            "change": str(ginfo.get("change") or ""),
            "decision": decision,
        })
        if ginfo.get("registry"):
            registry_games.append(str(gname))

    games_list.sort(key=lambda item: (-int(item["bytes"]), str(item["name"]).lower()))
    overall = parsed.get("overall") if isinstance(parsed.get("overall"), dict) else {}
    errors = parsed.get("errors") if isinstance(parsed.get("errors"), dict) else {}
    total_games = (
        int(overall["totalGames"])
        if overall.get("totalGames") is not None
        else len(games_list)
    )
    total_bytes = (
        int(overall["totalBytes"])
        if overall.get("totalBytes") is not None
        else sum(int(g["bytes"]) for g in games_list)
    )
    return {
        "total_games": max(0, total_games),
        "total_bytes": max(0, total_bytes),
        "games": games_list,
        "registry_games": sorted(registry_games),
        "some_games_failed": errors.get("someGamesFailed") is True,
    }


FIND_LUDUSAVI_SNIPPET = r"""
def _find_ludusavi():
    import glob as _glob
    found = shutil.which("ludusavi")
    if found:
        return found
    lad = os.environ.get("LOCALAPPDATA", "")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    cands = [
        os.path.join(lad, "Microsoft", "WinGet", "Links", "ludusavi.exe") if lad else "",
        os.path.join(lad, "Programs", "Ludusavi", "ludusavi.exe") if lad else "",
        os.path.join(pf, "Ludusavi", "ludusavi.exe") if pf else "",
        r"C:\Program Files\Ludusavi\ludusavi.exe",
    ]
    if lad:
        cands.extend(
            sorted(_glob.glob(os.path.join(lad, "Microsoft", "WinGet", "Packages", "mtkennerly.ludusavi*", "ludusavi.exe")))
        )
    for p in cands:
        try:
            if p and os.path.isfile(p):
                return p
        except OSError:
            continue
    return None
"""


def run_save_backup(
    transport: HandheldTransport,
    *,
    dry_run: bool = True,
    preferred_data_root: str = "",
    custom_emulation_root: str | None = None,
    force_native: bool = False,
    extra_save_dirs: list[tuple[str, str]] | None = None,
    only_games: list[str] | None = None,
    include_emulators: bool = True,
    timeout: int = SAVE_BACKUP_TIMEOUT_SECONDS,
    ludusavi_timeout: int = 1800,
) -> dict:
    """Preview or back up local PC and EmuDeck game saves on demand to the safe backup folder.

    Args:
        transport: Active handheld transport.
        dry_run: When True, previews detected save folders and byte totals without writing archives.
        preferred_data_root: Optional companion backup root override.
        custom_emulation_root: Optional explicit emulation root folder override.
        force_native: When True, uses the built-in versioned folder + EmuDeck zip engine directly.
        extra_save_dirs: Optional additional ``(label, path)`` save roots to include in native mode.
        only_games: Back up just these games. None means every game, and an empty list means no game.
        include_emulators: When False, leaves out the EmuDeck saves.
        timeout: Transport Python execution timeout in seconds.
        ludusavi_timeout: Subprocess timeout in seconds when invoking Ludusavi CLI.
    """
    env = discover_environment(
        transport,
        preferred_data_root=preferred_data_root,
        custom_emulation_root=custom_emulation_root,
    )
    if not env.backup_root:
        return {
            "ok": False,
            "dry_run": dry_run,
            "error": "Could not resolve a safe backup folder.",
            "backup_dir": "",
        }
    backup_target = _saves_backup_dir(env.backup_root)
    custom_pairs = [[str(lbl), str(p)] for (lbl, p) in (extra_save_dirs or []) if str(lbl).strip() and str(p).strip()]

    py = (
        REMOTE_SAVE_COPY_SNIPPET
        + "\nimport glob, re, subprocess\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + FIND_LUDUSAVI_SNIPPET
        + r"""
backup_dir = %s
dry_run = %s
only_games = %s
emu_roots = %s
force_native = %s
extra_pairs = %s
ludusavi_timeout = %s

if not backup_dir:
    print(json.dumps({"engine": "none", "ok": False, "error": "Could not resolve a safe backup folder."}))
    raise SystemExit(0)
if os.name == "nt" and str(backup_dir).strip().startswith("/"):
    raise ValueError(f"Drive-less forward-slash backup path blocked on Windows: {backup_dir}")

def _safe_isfile(p):
    try:
        return bool(p and os.path.isfile(p))
    except OSError:
        return False

def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

skipped_files = []
skipped_links = []

def _run_emudeck_backup():
    try:
        info = backup_emudeck_zip(emu_roots, backup_dir, dry_run)
    except (OSError, zipfile.BadZipFile) as exc:
        return None, f"EmuDeck saves were not backed up: {exc}"
    if info:
        skipped_files.extend(info.pop("skipped_files"))
        skipped_links.extend(info.pop("skipped_links"))
        if not info["files"]:
            info = None
    return info, ""

ludusavi = None if force_native else _find_ludusavi()

# Ludusavi backs up everything when it is given no names, so an empty choice must not reach it.
if ludusavi and only_games != []:
    args = [ludusavi, "backup", "--path", backup_dir, "--api"]
    if dry_run:
        args.append("--preview")
    else:
        args.append("--force")
    if only_games:
        args.extend(["--", *only_games])
    ludu_ok = False
    ludu_out = ""
    ludu_err = ""
    try:
        proc = subprocess.run(
            args,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=int(ludusavi_timeout),
        )
        ludu_ok = proc.returncode == 0
        ludu_out = proc.stdout
        ludu_err = (proc.stderr or "")[:1000]
    except (OSError, subprocess.TimeoutExpired) as exc:
        ludu_err = str(exc)
    emu_info, emu_error = _run_emudeck_backup()
    out = {
        "engine": "ludusavi",
        "ok": ludu_ok and not emu_error,
        "backup_dir": backup_dir,
        "ludusavi_json": ludu_out,
        "stderr": ludu_err,
        "emudeck": emu_info,
        "skipped_files": skipped_files,
        "skipped_links": skipped_links,
    }
    if not out["ok"]:
        problems = [] if ludu_ok else ["Ludusavi backup failed: " + (ludu_err or "no details were given")]
        out["error"] = " ".join(problems + ([emu_error] if emu_error else []))
    print(json.dumps(out))
else:
    up = os.environ.get("USERPROFILE", "")
    appdata = os.environ.get("APPDATA", "")
    if extra_pairs:
        candidates = [(str(lbl), str(pth)) for lbl, pth in extra_pairs]
    else:
        candidates = []
        if up:
            candidates.extend([
                ("Documents Saves", os.path.join(up, "Documents", "My Games")),
                ("Saved Games", os.path.join(up, "Saved Games")),
                ("Cyberpunk 2077", os.path.join(up, "Saved Games", "CD Projekt Red", "Cyberpunk 2077")),
            ])
        if appdata:
            candidates.append(("Stardew Valley", os.path.join(appdata, "StardewValley", "Saves")))

    found = []
    seen_sources = []
    for label, p in candidates:
        if not p or not _is_dir(p) or _is_link(p):
            continue
        try:
            norm_p = os.path.normcase(os.path.realpath(p))
        except OSError:
            continue
        is_nested_or_dup = False
        for existing_root in seen_sources:
            try:
                if norm_p == existing_root or os.path.commonpath([existing_root, norm_p]) == existing_root:
                    is_nested_or_dup = True
                    break
            except ValueError:
                continue
        if is_nested_or_dup:
            continue
        seen_sources.append(norm_p)
        if only_games is not None and label not in only_games:
            continue
        files, tot_b = _scan_save_tree(p, skipped_files, skipped_links)
        if files:
            found.append({"label": label, "path": p, "files": len(files), "bytes": tot_b, "_tree": files})

    emu_info, emu_error = _run_emudeck_backup()
    snap_id = ""
    snap_dir = ""
    if not dry_run and found:
        try:
            os.makedirs(backup_dir, exist_ok=True)
            _require_free_space(backup_dir, sum(item["bytes"] for item in found))
            snap_id = _unique_stamp_name(backup_dir, "NativeFolders")
            snap_dir = os.path.join(backup_dir, snap_id)
            os.makedirs(snap_dir, exist_ok=True)
            folders_manifest = []
            total_files = 0
            total_bytes = 0
            for idx, item in enumerate(found):
                safe_key = re.sub(r"[^A-Za-z0-9._-]+", "_", item["label"]).strip("_") or f"folder_{idx}"
                folder_key = f"{idx}_{safe_key}"
                dst_root = os.path.join(snap_dir, folder_key)
                os.makedirs(dst_root, exist_ok=True)
                file_records = []
                for full_src, rel_p, _scanned_sz in item["_tree"]:
                    dst_p = os.path.join(dst_root, *rel_p.split("/"))
                    os.makedirs(os.path.dirname(dst_p), exist_ok=True)
                    try:
                        sz, digest = _copy_stable(full_src, lambda: open(dst_p, "wb"))
                        shutil.copystat(full_src, dst_p)
                    except OSError as exc:
                        if exc.errno == errno.ENOSPC:
                            raise
                        skipped_files.append({"path": full_src, "reason": str(exc)})
                        if os.path.exists(dst_p):
                            os.remove(dst_p)
                        continue
                    if _sha256_file(dst_p) != digest:
                        raise OSError(f"The backup copy of {full_src} failed verification.")
                    file_records.append({"rel_path": rel_p, "bytes": sz, "sha256": digest})
                folders_manifest.append({
                    "label": item["label"],
                    "folder_key": folder_key,
                    "source_path": item["path"],
                    "file_count": len(file_records),
                    "total_bytes": sum(rec["bytes"] for rec in file_records),
                    "files": file_records,
                })
                total_files += len(file_records)
                total_bytes += sum(rec["bytes"] for rec in file_records)

            manifest_obj = {
                "snapshot_id": snap_id,
                "kind": "native_folders",
                "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "total_games": len(folders_manifest),
                "total_files": total_files,
                "total_bytes": total_bytes,
                "skipped_files": skipped_files,
                "folders": folders_manifest,
            }
            manifest_tmp = os.path.join(snap_dir, "snapshot_manifest.json.tmp")
            manifest_final = os.path.join(snap_dir, "snapshot_manifest.json")
            with open(manifest_tmp, "w", encoding="utf-8", newline="\n") as mfh:
                mfh.write(json.dumps(manifest_obj, indent=2) + "\n")
                mfh.flush()
                os.fsync(mfh.fileno())
            os.replace(manifest_tmp, manifest_final)
        except OSError as exc:
            if snap_dir and os.path.isdir(snap_dir):
                shutil.rmtree(snap_dir, ignore_errors=True)
            print(json.dumps({"engine": "native_folders", "ok": False, "backup_dir": backup_dir, "error": str(exc)}))
            raise SystemExit(0)

    clean_found = [{k: v for k, v in item.items() if k != "_tree"} for item in found]
    summary_games = [{"name": item["label"], "bytes": item["bytes"], "files": item["files"]} for item in clean_found]
    if emu_info:
        summary_games.append({
            "name": "EmuDeck Saves",
            "bytes": int(emu_info.get("bytes") or 0),
            "files": int(emu_info.get("files") or 0),
        })
    print(json.dumps({
        "engine": "native_folders",
        "ok": not emu_error,
        "error": emu_error,
        "skipped_files": skipped_files,
        "skipped_links": skipped_links,
        "backup_dir": backup_dir,
        "snapshot_id": snap_id,
        "snapshot_dir": snap_dir,
        "emudeck": emu_info,
        "found": clean_found,
        "games_summary": {
            "total_games": len(summary_games),
            "total_bytes": sum(int(g["bytes"]) for g in summary_games),
            "games": summary_games,
        },
        "tip": "Install Ludusavi via winget for 15,000+ game save detection.",
    }))
""" % (  # noqa: UP031
        json.dumps(backup_target),
        repr(bool(dry_run)),
        repr(None if only_games is None else [str(name) for name in only_games]),
        json.dumps(env.emulation_roots if include_emulators else []),
        repr(bool(force_native)),
        json.dumps(custom_pairs),
        repr(max(15, int(ludusavi_timeout))),
    )
    )

    warnings: list[str] = []
    if not dry_run:
        proc_res = transport.run_powershell(_RUNNING_PROCESS_QUERY, timeout=10)
        active = _parse_running_processes(proc_res.stdout)[1] if proc_res.ok else []
        if active:
            warnings.append(
                f"{', '.join(active)} was running during this backup. Close it and back up again to be sure the "
                "latest progress is included."
            )

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return {
            "ok": False,
            "dry_run": dry_run,
            "error": lost_connection(res, "The backup may still be running. Look in the list of backups in a few minutes.")
            or (res.stderr or "Save backup check failed").strip(),
            "backup_dir": backup_target,
        }
    try:
        data = json.loads(res.stdout)
    except json.JSONDecodeError:
        return {
            "ok": False,
            "dry_run": dry_run,
            "error": "Save backup returned unexpected output.",
            "backup_dir": backup_target,
        }

    if data.get("engine") == "ludusavi":
        raw_ludu = str(data.pop("ludusavi_json", "") or "")
        summary = parse_ludusavi_api_output(raw_ludu)
        emu = data.get("emudeck")
        if isinstance(emu, dict) and int(emu.get("files") or 0) > 0:
            summary["games"].append({
                "name": "EmuDeck Saves",
                "bytes": int(emu.get("bytes") or 0),
                "files": int(emu.get("files") or 0),
            })
            summary["total_games"] += 1
            summary["total_bytes"] += int(emu.get("bytes") or 0)
        data["games_summary"] = summary

        if summary["some_games_failed"] and data.get("ok"):
            data["ok"] = False
            data["partial"] = True
            data["error"] = "Ludusavi reported that some games could not be backed up. Open Ludusavi to see which."
        if summary["registry_games"]:
            warnings.append(
                "These games also keep saves in the Windows registry, which Ally Companion backs up but does not "
                f"restore: {', '.join(summary['registry_games'][:10])}. Use Ludusavi itself to restore them."
            )

    if not data.get("error"):
        data.pop("error", None)
    skipped = data.setdefault("skipped_files", [])
    if data.setdefault("skipped_links", []):
        warnings.append(linked_items_warning(data["skipped_links"]))
    emu_part = data.get("emudeck") if isinstance(data.get("emudeck"), dict) else {}
    saved_as = [str(x) for x in (data.get("snapshot_id"), emu_part.get("snapshot_id")) if x]
    if data.get("engine") == "ludusavi" and data.get("ok"):
        saved_as.insert(0, "ludusavi_latest")
    if skipped:
        data["partial"] = True
        warnings.append(describe_incomplete_backup(skipped, " and ".join(saved_as)))
        if not dry_run:
            data["ok"] = False
            data["error"] = " ".join(x for x in (str(data.get("error") or ""), warnings[-1]) if x)
    elif not dry_run and data.get("ok") and not data["games_summary"]["games"]:
        data["ok"] = False
        data["nothing_to_back_up"] = True
        data["error"] = "No save files were found, so nothing was backed up."
    data["warnings"] = warnings
    data["dry_run"] = dry_run
    return data


def list_save_snapshots(
    transport: HandheldTransport,
    preferred_data_root: str = "",
    *,
    timeout: int = 30,
) -> dict:
    """List available versioned save snapshots and EmuDeck save archives with local timestamps and sizes."""
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        return {"ok": False, "backup_dir": "", "snapshots": [], "error": "Could not resolve a safe backup folder."}
    backup_target = _saves_backup_dir(env.backup_root)

    py = (
        "import datetime, hashlib, json, os, zipfile\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + r"""
def _ignore_walk_err(_err):
    return None

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

def _safe_isfile(p):
    try:
        return bool(p and os.path.isfile(p))
    except OSError:
        return False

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

def _safe_listdir(p):
    try:
        return os.listdir(p)
    except OSError:
        return []

backup_dir = %s
if not backup_dir or not _safe_isdir(backup_dir):
    print(json.dumps({"ok": True, "backup_dir": backup_dir, "snapshots": [], "last_backups": {}}))
    raise SystemExit(0)

def _dir_bytes(root):
    tot = 0
    try:
        walker = os.walk(root, onerror=_ignore_walk_err)
    except OSError:
        return 0
    for r, dnames, fs in walker:
        dnames[:] = [d for d in dnames if not _safe_islink(os.path.join(r, d))]
        for f in fs:
            p = os.path.join(r, f)
            try:
                if not _safe_islink(p):
                    tot += int(os.stat(p).st_size)
            except OSError:
                pass
    return tot

def _ludu_payload_file_count(root):
    cnt = 0
    try:
        walker = os.walk(root, onerror=_ignore_walk_err)
    except OSError:
        return 0
    abs_root = os.path.normcase(os.path.abspath(root))
    for r, dnames, fs in walker:
        dnames[:] = [d for d in dnames if not _safe_islink(os.path.join(r, d))]
        is_top = os.path.normcase(os.path.abspath(r)) == abs_root
        for f in fs:
            if is_top and f.lower() == "mapping.yaml":
                continue
            p = os.path.join(r, f)
            if not _safe_islink(p) and _safe_isfile(p):
                cnt += 1
    return cnt

# When each game was last backed up. A backup of the whole game counts before one with only some of its saves.
last_backups = {}

def _epoch(text):
    raw = str(text).strip().strip("'\"")
    try:
        # Ludusavi writes "2026-12-23T08:29:03.040268Z", which older Pythons cannot read.
        return int(datetime.datetime.fromisoformat(raw[:19] + "+00:00" if raw.endswith("Z") else raw).timestamp())
    except (OverflowError, ValueError):
        return 0

def _note_backup(label, at, single_saves=False):
    label = str(label or "")
    if label.startswith("EmuDeck Saves"):
        label = "EmuDeck Saves"
    known = last_backups.get(label)
    if label and at and (known is None or (single_saves, -at) < (known["single_saves"], -known["at"])):
        last_backups[label] = {"at": at, "single_saves": single_saves}

def _read_mapping(path, folder_name):
    # The file's own date is no use here: Sync Now writes the file again.
    name, at = folder_name, 0
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            for line in fh:
                if line.startswith("name:"):
                    name = line[5:].strip()
                    if name.startswith('"'):
                        name = json.loads(name)
                    elif name.startswith("'"):
                        name = name[1:-1].replace("''", "'")
                elif line.strip().startswith("when:"):
                    at = max(at, _epoch(line.split(":", 1)[1]))
        at = at or int(os.path.getmtime(path))
    except (OSError, ValueError):
        pass
    return name, at

snapshots = []
ludu_games = []
ludu_marks = {}  # changes with every new backup of the game, so a copy elsewhere can be compared
ludu_bytes = 0
ludu_files = 0
ludu_latest_mtime = 0.0

for entry in sorted(_safe_listdir(backup_dir)):
    full = os.path.join(backup_dir, entry)
    if _safe_islink(full) or entry.startswith(".ally-deleting-"):
        continue
    if _safe_isdir(full):
        manifest_p = os.path.join(full, "snapshot_manifest.json")
        mapping_yaml = os.path.join(full, "mapping.yaml")
        if _safe_isfile(manifest_p):
            try:
                with open(manifest_p, "r", encoding="utf-8") as mfh:
                    meta = json.loads(mfh.read())
                folders = meta.get("folders") if isinstance(meta.get("folders"), list) else []
                snapshots.append({
                    "snapshot_id": entry,
                    "kind": str(meta.get("kind") or ("pre_restore" if entry.startswith("pre_restore_") else "native_folders")),
                    "created_at": str(meta.get("created_at") or fmt_epoch_local(os.path.getmtime(manifest_p))),
                    "size_bytes": int(meta.get("total_bytes") if meta.get("total_bytes") is not None else _dir_bytes(full)),
                    "archive_bytes": _dir_bytes(full),
                    "game_count": int(meta.get("total_games") if meta.get("total_games") is not None else len(folders)),
                    "file_count": int(meta.get("total_files") or sum(int(f.get("file_count") or 0) for f in folders if isinstance(f, dict))),
                    "games": [str(f.get("label") or "") for f in folders if isinstance(f, dict) and f.get("label")],
                    "incomplete": [
                        str(f["label"]) for f in folders
                        if isinstance(f, dict) and f.get("label") and (meta.get("skipped_files") or meta.get("registry_left_out") or meta.get("links_left_out") or f.get("file_count") == 0)
                    ],
                    "path": full,
                })
                if snapshots[-1]["kind"] == "automatic":
                    snapshots[-1].update({k: meta.get(k) for k in ("reason", "keep_until", "forever", "mods", "registry_left_out", "links_left_out")})
                if snapshots[-1]["kind"] != "pre_restore":
                    for label in snapshots[-1]["games"]:
                        _note_backup(label, _epoch(snapshots[-1]["created_at"]), snapshots[-1]["kind"] == "chosen_saves" or label in snapshots[-1]["incomplete"])
            except (OSError, ValueError):
                continue
        elif _safe_isfile(mapping_yaml):
            ludu_games.append(entry)
            try:
                with open(mapping_yaml, "rb") as mark_fh:
                    ludu_marks[entry] = hashlib.sha256(mark_fh.read()).hexdigest()
            except OSError:
                pass
            _note_backup(*_read_mapping(mapping_yaml, entry))
            ludu_bytes += _dir_bytes(full)
            ludu_files += _ludu_payload_file_count(full)
            try:
                ludu_latest_mtime = max(ludu_latest_mtime, os.path.getmtime(mapping_yaml))
            except OSError:
                pass
    elif _safe_isfile(full) and entry.lower().endswith(".zip"):
        try:
            st = os.stat(full)
            created_iso = fmt_epoch_local(st.st_mtime)
            game_count = 1
            file_count = 0
            size_b = int(st.st_size)
            games_names = []
            with zipfile.ZipFile(full, "r") as zf:
                names = [n for n in zf.namelist() if not n.endswith("/")]
                if "_ally_snapshot_manifest.json" in names:
                    mdata = json.loads(zf.read("_ally_snapshot_manifest.json").decode("utf-8"))
                    created_iso = str(mdata.get("created_at") or created_iso)
                    game_count = int(mdata.get("total_games") or 1)
                    file_count = int(mdata.get("total_files") or max(0, len(names) - 1))
                    size_b = int(mdata.get("total_bytes") or size_b)
                    for fm in (mdata.get("folders") or []):
                        if isinstance(fm, dict) and fm.get("label"):
                            games_names.append(str(fm["label"]))
                else:
                    file_count = len(names)
                    top_dirs = sorted({n.split("/", 1)[0] for n in names if "/" in n})
                    game_count = max(1, len(top_dirs))
                    games_names = top_dirs
            snapshots.append({
                "snapshot_id": entry,
                "kind": "emudeck_zip" if entry.startswith("EmuDeckSaves_") else "zip_archive",
                "created_at": created_iso,
                "size_bytes": size_b,
                "archive_bytes": int(st.st_size),
                "game_count": game_count,
                "file_count": file_count,
                "games": games_names,
                "path": full,
            })
            for label in games_names:
                _note_backup(label, _epoch(created_iso))
        except (OSError, zipfile.BadZipFile, ValueError):
            continue

if ludu_games:
    try:
        ts = ludu_latest_mtime or os.path.getmtime(backup_dir)
    except OSError:
        ts = ludu_latest_mtime
    snapshots.append({
        "snapshot_id": "ludusavi_latest",
        "kind": "ludusavi",
        "created_at": fmt_epoch_local(ts),
        "size_bytes": ludu_bytes,
        "game_count": len(ludu_games),
        "file_count": ludu_files,
        "games": sorted(ludu_games),
        "marks": ludu_marks,
        "path": backup_dir,
    })

snapshots.sort(key=lambda s: (str(s.get("created_at") or ""), str(s.get("snapshot_id") or "")), reverse=True)
print(json.dumps({"ok": True, "backup_dir": backup_dir, "snapshots": snapshots, "last_backups": last_backups}))
""" % json.dumps(backup_target)  # noqa: UP031
    )

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return {
            "ok": False,
            "backup_dir": backup_target,
            "snapshots": [],
            "error": (res.stderr or "Could not list save snapshots.").strip(),
        }
    return json.loads(res.stdout)


def only_backup_of(listing: dict, snapshot_id: str) -> list[str]:
    """Name the games that have no other complete backup on the handheld. When unsure, a game is named."""

    def label(name: object) -> str:
        text = str(name)
        return "EmuDeck Saves" if text.startswith("EmuDeck Saves") else text

    here: set[str] = set()
    elsewhere: set[str] = set()
    for snap in listing.get("snapshots") or []:
        names = {label(n) for n in snap.get("games") or []}
        if snap.get("snapshot_id") == snapshot_id:
            here = set() if snap.get("kind") == "pre_restore" else names
        elif snap.get("kind") not in ("pre_restore", "chosen_saves"):  # these hold only a part, or saves that were replaced
            elsewhere |= names - {label(n) for n in snap.get("incomplete") or []}
    return sorted(here - elsewhere)


def delete_save_snapshot(
    transport: HandheldTransport,
    *,
    snapshot_id: str,
    dry_run: bool = True,
    preferred_data_root: str = "",
    timeout: int = 120,
) -> dict:
    """Delete one old backup from the handheld. The current backup of the games cannot be deleted."""
    name = validate_single_folder_name(snapshot_id, "backup name")
    listing = list_save_snapshots(transport, preferred_data_root=preferred_data_root)
    if not listing.get("ok"):
        raise SafetyViolationError(str(listing.get("error") or "Could not read the backups on the handheld."))
    # The check takes spaces off the name, and the name without them can be another backup.
    found = next((s for s in listing["snapshots"] if s.get("snapshot_id") == name == snapshot_id), None)
    if found is None:
        raise SafetyViolationError("This backup is not on the handheld any more.")
    if found.get("kind") == "ludusavi":
        raise SafetyViolationError("This is the current backup of your games, so it can't be deleted.")
    out = {
        "ok": True, "dry_run": dry_run, "snapshot_id": name, "size_bytes": found.get("size_bytes", 0),
        "only_backup_of": only_backup_of(listing, name),
    }
    if dry_run:
        return out
    py = (
        "import json, os, shutil, stat, sys\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + r"""
backup_dir, name = %s, %s
full = os.path.join(backup_dir, name)

def _is_link(p):
    st = os.lstat(p)
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & 0x400)

def _writable_again(function, path, _error):
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    function(path)

def _remove(path):
    if os.path.isdir(path) and not _is_link(path):
        shutil.rmtree(path, onerror=_writable_again)
    else:
        os.remove(path)

if _is_link(full) or not (
    os.path.isfile(os.path.join(full, "snapshot_manifest.json")) or (os.path.isfile(full) and name.lower().endswith(".zip"))
):
    print(json.dumps({"ok": False, "error": "This is not a backup that Ally Companion made, so it was left alone."}))
    sys.exit(0)
# Renamed first: half of a backup must never look like a whole one.
gone = os.path.join(backup_dir, ".ally-deleting-" + name)
try:
    if os.path.lexists(gone):
        _remove(gone)
    os.rename(full, gone)
except OSError as exc:
    print(json.dumps({"ok": False, "error": f"The backup is in use, so nothing was deleted. Try again. ({exc})"}))
    sys.exit(0)
left = []
for entry in os.listdir(backup_dir):
    if entry.startswith(".ally-deleting-"):
        try:
            _remove(os.path.join(backup_dir, entry))
        except OSError:
            left.append(entry)
print(json.dumps({"ok": True, "left": left}))
""" % (json.dumps(listing["backup_dir"]), json.dumps(name))  # noqa: UP031
    )
    with device_operation(transport, "saves.delete"):
        res = transport.run_python(py, timeout=timeout)
    done = parse_remote_json_result(
        res, "The handheld did not say whether the backup was deleted. Choose Refresh to see.",
        if_lost="The backup may already be deleted. Choose Refresh to see.",
    )
    if not done.get("ok"):
        raise SafetyViolationError(str(done.get("error") or "The backup could not be deleted."))
    if done.get("left"):
        out["warnings"] = ["Some of its files are in use and take up space until the next time you delete a backup."]
    return out


def preview_or_restore_save_snapshot(
    transport: HandheldTransport,
    *,
    snapshot_id: str,
    dry_run: bool = True,
    preferred_data_root: str = "",
    target_overrides: dict[str, str] | None = None,
    only_games: list[str] | None = None,
    timeout: int = SAVE_BACKUP_TIMEOUT_SECONDS,
    proc_timeout: int = 10,
) -> dict:
    """Preview or restore a save snapshot after verifying zero active game/emulator processes and creating a pre_restore backup.

    ``only_games`` restores just the named games. None restores all of them, and an empty list is refused.
    """
    if only_games is not None and not only_games:
        raise SafetyViolationError("Choose at least one game to restore.")
    safe_snap_id = validate_single_folder_name(snapshot_id, "snapshot ID")
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        raise SafetyViolationError("Could not resolve a safe backup folder for save restore.")
    backup_target = _saves_backup_dir(env.backup_root)

    clean_overrides: dict[str, str] = {}
    for k, v in (target_overrides or {}).items():
        val = str(v or "").strip()
        if not val:
            continue
        val = assert_safe_windows_target(val)
        clean_overrides[str(k)] = val

    if safe_snap_id == "ludusavi_latest" and clean_overrides:
        raise SafetyViolationError("Ludusavi always puts saves back where each game keeps them, so another place can't be chosen.")

    proc_res = transport.run_powershell(_RUNNING_PROCESS_QUERY, timeout=proc_timeout)
    running_names, blocking = _parse_running_processes(proc_res.stdout)
    if not proc_res.ok or not running_names:
        raise SafetyViolationError(
            f"Could not check which games are running, so nothing was restored. Try again. ({(proc_res.stderr or 'no answer').strip()})"
        )
    if blocking:
        raise SafetyViolationError(
            f"Cannot restore saves while a game or emulator is running ({', '.join(blocking)}). "
            "Save and exit the game before restoring."
        )

    pre_restore_id = f"pre_restore_{datetime.now().astimezone():%Y%m%d_%H%M%S}"
    py = (
        "import datetime, glob, hashlib, json, os, posixpath, re, shutil, stat, subprocess, sys, zipfile\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + r"""
backup_dir = %s
snap_id = %s
dry_run = %s
overrides = %s
only_games = %s
running_procs = set(%s)
pre_restore_id = %s
process_query = %s
known_processes = set(%s)
emulator_prefixes = tuple(%s)
store_utilities = set(%s)

def _assert_nothing_running():
    # A game may have been started since the first check, so ask again right before saves are replaced.
    ps_exe = shutil.which("powershell.exe")
    if not ps_exe and os.name != "nt":
        return
    proc = subprocess.run(
        [ps_exe or "powershell.exe", "-NoProfile", "-NonInteractive", "-Command", process_query],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError("Could not check for running games right before the restore, so nothing was replaced.")
    blocking = set()
    for token in re.split(r"[,\r\n]+", proc.stdout):
        token = token.strip().lower()
        name = token.removeprefix("game:").removesuffix(".exe")
        if name in known_processes or name.startswith(emulator_prefixes) or name.endswith("-shipping") or (
            token.startswith("game:") and name not in store_utilities
        ):
            blocking.add(name)
    if blocking:
        raise RuntimeError(f"Cannot restore saves while a game or emulator is running ({', '.join(sorted(blocking))}).")

def _write_pre_manifest(pre_dir, payload):
    tmp = os.path.join(pre_dir, "snapshot_manifest.json.tmp")
    final = os.path.join(pre_dir, "snapshot_manifest.json")
    with open(tmp, "w", encoding="utf-8", newline="\n") as pmf:
        pmf.write(json.dumps(payload, indent=2) + "\n")
        pmf.flush()
        os.fsync(pmf.fileno())
    os.replace(tmp, final)
    if not os.path.isfile(final):
        raise RuntimeError("Mandatory pre_restore safety backup manifest failed verification.")

def _require_free_space(folder, needed):
    free = shutil.disk_usage(folder).free
    if free < needed + 256 * 1024 * 1024:
        raise RuntimeError(f"Not enough free space to restore safely: {needed / 1e6:,.0f} MB needed plus a margin, {free / 1e6:,.0f} MB free.")

def _ignore_walk_err(_err):
    return None

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

def _safe_isfile(p):
    try:
        return bool(p and os.path.isfile(p))
    except OSError:
        return False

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

blocked_win_prefixes = (
    "c:\\windows", "c:\\programdata", "c:\\recovery", "c:\\boot", "c:\\efi",
    "c:\\system volume information", "c:\\$recycle.bin",
    "c:\\program files\\windowsapps", "c:\\program files\\asus", "c:\\program files (x86)\\asus",
)
blocked_posix_prefixes = (
    "/windows", "/programdata", "/recovery", "/boot", "/efi",
    "/system volume information", "/$recycle.bin",
    "/program files/windowsapps", "/program files/asus", "/program files (x86)/asus",
    "/etc", "/proc", "/sys", "/dev", "/usr", "/bin", "/sbin", "/system", "/library",
    "/mnt/c/windows", "/mnt/c/programdata", "/mnt/c/recovery", "/mnt/c/boot", "/mnt/c/efi",
    "/mnt/c/system volume information", "/mnt/c/$recycle.bin",
    "/mnt/c/program files/windowsapps", "/mnt/c/program files/asus", "/mnt/c/program files (x86)/asus",
)
blocked_subpaths = ("\\appdata\\local\\asus", "\\appdata\\local\\microsoft\\windows", "\\ntuser.dat")
shortname_re = re.compile(r"^(?:progra|window|winnt|recove|system|users|docume|appdat|\$recyc)[a-z0-9_$-]*~\d+$", re.I)
reserved_stems = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}

def _check_segments_clean(segs, raw_p, allow_drive_prefix=False):
    seg_idx = 0
    for seg in segs:
        if not seg:
            continue
        is_first = seg_idx == 0
        seg_idx += 1
        if allow_drive_prefix and is_first and len(seg) == 2 and seg[1] == ":" and seg[0].isalpha():
            continue
        if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in seg):
            raise ValueError(f"Unsafe or NTFS stream character blocked for save restore: {raw_p}")
        if seg.endswith((".", " ")) or shortname_re.match(seg) or shortname_re.match(seg.rstrip(". ")):
            raise ValueError(f"Protected or trailing-dot/space path segment blocked for save restore: {raw_p}")
        if seg.split(".", 1)[0].strip().upper() in reserved_stems:
            raise ValueError(f"Reserved Windows device name blocked for save restore: {raw_p}")

def _assert_safe_dest(raw_p):
    cleaned = (raw_p or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise ValueError("Empty or invalid restore target path.")
    if cleaned.startswith(("\\\\", "//", "\\")):
        raise ValueError(f"UNC or drive-less backslash path blocked for save restore: {raw_p}")
    norm_slash = cleaned.replace("\\", "/")
    if ".." in [seg for seg in norm_slash.split("/") if seg]:
        raise ValueError(f"Path traversal blocked in restore path: {raw_p}")
    if cleaned.startswith("/"):
        if os.name == "nt":
            raise ValueError(f"Drive-less forward-slash path blocked on Windows: {raw_p}")
        if "\\" in cleaned:
            raise ValueError(f"Mixed path separators blocked in POSIX restore path: {raw_p}")
        raw_psegs = [seg for seg in cleaned.split("/") if seg]
        _check_segments_clean(raw_psegs, raw_p, allow_drive_prefix=False)
        pclean = posixpath.normpath(cleaned).rstrip("/")
        plow = "/" + "/".join(seg.rstrip(". ").lower() for seg in pclean.split("/") if seg)
        if pclean in ("", ".") or plow in ("/", "/users", "/mnt/c", "/mnt/c/users"):
            raise ValueError(f"Protected root blocked for save restore: {raw_p}")
        for pref in blocked_posix_prefixes:
            if plow == pref or plow.startswith(pref + "/"):
                raise ValueError(f"Protected root blocked for save restore: {raw_p}")
        for sub in blocked_subpaths:
            if sub.replace("\\", "/") in plow:
                raise ValueError(f"Protected user folder blocked for save restore: {raw_p}")
        return
    if not re.match(r"^[A-Za-z]:[/\\]", cleaned):
        raise ValueError(f"Restore target must be an absolute drive-qualified path: {raw_p}")
    wclean = cleaned.replace("/", "\\")
    raw_wsegs = [seg for seg in wclean.split("\\") if seg]
    _check_segments_clean(raw_wsegs, raw_p, allow_drive_prefix=True)
    wlow = "\\".join(
        seg.lower() if (idx == 0 and len(seg) == 2 and seg[1] == ":" and seg[0].isalpha()) else seg.rstrip(". ").lower()
        for idx, seg in enumerate(raw_wsegs)
    )
    if len(wlow) <= 3 or wlow == "c:\\users":
        raise ValueError(f"Protected root blocked for save restore: {raw_p}")
    for pref in blocked_win_prefixes:
        if wlow == pref or wlow.startswith(pref + "\\"):
            raise ValueError(f"Protected system folder blocked for save restore: {raw_p}")
    for sub in blocked_subpaths:
        if sub in wlow:
            raise ValueError(f"Protected user folder blocked for save restore: {raw_p}")

def _assert_no_reparse_or_escape(target_root, dest_file):
    if _safe_islink(target_root):
        raise ValueError(f"{target_root} is a link to another place, so nothing was restored there.")
    probe = target_root
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    if probe and os.path.exists(probe):
        if _safe_islink(probe):
            raise ValueError(f"{probe} is a link to another place, so nothing was restored there.")
        real_probe = os.path.realpath(probe)
        _assert_safe_dest(real_probe)
    real_base = os.path.normcase(os.path.realpath(target_root)) if os.path.exists(target_root) else os.path.normcase(os.path.abspath(target_root))
    cur_d = os.path.dirname(dest_file)
    while cur_d and len(cur_d) >= len(target_root):
        if os.path.exists(cur_d) or _safe_islink(cur_d):
            if _safe_islink(cur_d):
                raise ValueError(f"{cur_d} is a link to another place, so nothing was restored there.")
            real_cur = os.path.normcase(os.path.realpath(cur_d))
            if os.path.commonpath([real_base, real_cur]) != real_base:
                raise ValueError(f"Restore destination escaped target save folder: {dest_file}")
        nxt_d = os.path.dirname(cur_d)
        if nxt_d == cur_d:
            break
        cur_d = nxt_d

def _assert_safe_rel(rel_p):
    norm = (rel_p or "").replace("\\", "/")
    if not norm or not norm.strip() or norm.startswith("/") or norm.endswith("/") or "//" in norm or ":" in norm.split("/")[0] or "\x00" in norm:
        raise ValueError(f"Unsafe relative save path: {rel_p!r}")
    segs = norm.split("/")
    for s in segs:
        if not s or s in (".", "..") or s.endswith((".", " ")):
            raise ValueError(f"Unsafe path segment in snapshot: {rel_p!r}")
        if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in s):
            raise ValueError(f"Unsafe or NTFS stream character in snapshot path: {rel_p!r}")
        if s.split(".", 1)[0].strip().upper() in reserved_stems:
            raise ValueError(f"Reserved Windows device name blocked in snapshot: {rel_p!r}")
    pnorm = posixpath.normpath(norm)
    if pnorm in ("", ".", "..") or pnorm.startswith("../"):
        raise ValueError(f"Path traversal blocked in snapshot entry: {rel_p!r}")
    return segs

def _sha256_stream(rfh):
    h = hashlib.sha256()
    for buf in iter(lambda: rfh.read(1024 * 1024), b""):
        h.update(buf)
    return h.hexdigest()

def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(65536)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

def _scan_tree(root):
    files = []
    tot_b = 0
    if not _safe_isdir(root) or _safe_islink(root):
        return files, tot_b
    try:
        walker = os.walk(root, onerror=_ignore_walk_err)
    except OSError:
        return files, tot_b
    for r, dnames, fs in walker:
        dnames[:] = [d for d in dnames if not _safe_islink(os.path.join(r, d))]
        for f in sorted(fs):
            full = os.path.join(r, f)
            try:
                if _safe_islink(full):
                    continue
                sz = int(os.stat(full).st_size)
            except OSError:
                continue
            rel = os.path.relpath(full, root).replace("\\", "/")
            files.append((full, rel, sz))
            tot_b += sz
    return files, tot_b

def _unique_pre_restore_name(parent_dir):
    cand = pre_restore_id
    idx = 1
    while os.path.exists(os.path.join(parent_dir, cand)):
        cand = f"{pre_restore_id}_{idx}"
        idx += 1
    return cand

if snap_id == "ludusavi_latest":
    import subprocess as _sp

    if not _safe_isdir(backup_dir) or _safe_islink(backup_dir):
        print(json.dumps({"ok": False, "error": "Save snapshot not found: ludusavi_latest"}))
        sys.exit(0)
    ludu_game_dirs = [
        d for d in sorted(os.listdir(backup_dir))
        if _safe_isdir(os.path.join(backup_dir, d))
        and not _safe_islink(os.path.join(backup_dir, d))
        and _safe_isfile(os.path.join(backup_dir, d, "mapping.yaml"))
    ]
    if not ludu_game_dirs:
        print(json.dumps({"ok": False, "error": "Save snapshot not found: ludusavi_latest"}))
        sys.exit(0)

    ludusavi_exe = shutil.which("ludusavi")
    if not ludusavi_exe:
        _lad_r = os.environ.get("LOCALAPPDATA", "")
        _pf_r = os.environ.get("ProgramFiles", r"C:\Program Files")
        _ludu_r_cands = [
            os.path.join(_lad_r, "Microsoft", "WinGet", "Links", "ludusavi.exe") if _lad_r else "",
            os.path.join(_lad_r, "Programs", "Ludusavi", "ludusavi.exe") if _lad_r else "",
            os.path.join(_pf_r, "Ludusavi", "ludusavi.exe") if _pf_r else "",
            r"C:\Program Files\Ludusavi\ludusavi.exe",
        ]
        if _lad_r:
            _ludu_r_cands.extend(
                sorted(glob.glob(os.path.join(_lad_r, "Microsoft", "WinGet", "Packages", "mtkennerly.ludusavi*", "ludusavi.exe")))
            )
        for cand_ludu in _ludu_r_cands:
            if cand_ludu and _safe_isfile(cand_ludu):
                ludusavi_exe = cand_ludu
                break
    if not ludusavi_exe:
        print(json.dumps({
            "ok": False,
            "error": "Ludusavi CLI is not installed on the handheld; install Ludusavi to restore ludusavi_latest directly or export ludusavi_latest.zip.",
        }))
        sys.exit(0)

    try:
        prev_proc = _sp.run(
            [ludusavi_exe, "restore", "--path", backup_dir, "--api", "--preview"],
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            timeout=180,
        )
        if prev_proc.returncode != 0 or not (prev_proc.stdout or "").strip():
            err_msg = (prev_proc.stderr or prev_proc.stdout or "Ludusavi restore preview failed.").strip()[:400]
            raise RuntimeError(err_msg)
        ludu_data = json.loads(prev_proc.stdout)
        raw_games = ludu_data.get("games") if isinstance(ludu_data.get("games"), dict) else {}
        if only_games is not None:
            absent = [n for n in only_games if n not in raw_games]
            if absent:
                raise ValueError(f"{absent[0]} is not in this backup.")
            raw_games = {n: raw_games[n] for n in only_games}

        # Ludusavi keeps registry saves in registry.yaml, directly or inside a zip. Check the files as well as the
        # preview, because a registry value replaced without a backup cannot be brought back.
        registry_names = set()
        for gdir in ludu_game_dirs:
            has_registry = False
            for r_dir, _dns, f_names in os.walk(os.path.join(backup_dir, gdir)):
                for f_name in f_names:
                    if f_name.lower().startswith("registry") and f_name.lower().endswith((".yaml", ".reg")):
                        has_registry = True
                    elif f_name.lower().endswith(".zip"):
                        with zipfile.ZipFile(os.path.join(r_dir, f_name)) as gzf:
                            if any(n.rsplit("/", 1)[-1].lower().startswith("registry") for n in gzf.namelist()):
                                has_registry = True
            if has_registry:
                registry_names.add(gdir)
                with open(os.path.join(backup_dir, gdir, "mapping.yaml"), "r", encoding="utf-8-sig") as mfh:
                    for line in mfh:
                        if line.startswith("name:"):
                            registry_names.add(line[5:].strip().strip("'\""))
                            break
        registry_keys = {re.sub(r"[^a-z0-9]+", "", n.lower()) for n in registry_names}

        if overrides:
            raise ValueError(
                "Ludusavi always puts saves back where each game keeps them, so another place can't be chosen."
            )

        import tempfile as _ludu_tf

        _broad_roots = set()
        for _br in (
            os.environ.get("USERPROFILE", ""),
            os.environ.get("APPDATA", ""),
            os.environ.get("LOCALAPPDATA", ""),
            _ludu_tf.gettempdir(),
            "/tmp",
            "/private/tmp",
            "/var/folders",
            "/private/var/folders",
        ):
            if _br:
                _broad_roots.add(os.path.normcase(os.path.abspath(_br)).rstrip("\\/"))
                try:
                    _broad_roots.add(os.path.normcase(os.path.realpath(_br)).rstrip("\\/"))
                except OSError:
                    pass

        def _rel_depth(ancestor, child):
            try:
                rel = os.path.relpath(child, ancestor).replace("\\", "/")
            except ValueError:
                return 999
            if rel in ("", "."):
                return 0
            if rel.startswith(".."):
                return 999
            return len([s for s in rel.split("/") if s])

        def _is_valid_cluster_root(cand_root, left_dir, right_dir):
            norm_c = os.path.normcase(os.path.abspath(cand_root)).rstrip("\\/")
            if norm_c in _broad_roots:
                return False
            try:
                if os.path.normcase(os.path.realpath(cand_root)).rstrip("\\/") in _broad_roots:
                    return False
            except OSError:
                pass
            if _rel_depth(cand_root, left_dir) > 2 or _rel_depth(cand_root, right_dir) > 2:
                return False
            try:
                _assert_safe_dest(cand_root)
                return True
            except ValueError:
                return False

        def _partition_files_by_safe_root(vfiles_list):
            clusters = []
            for fp, sz in vfiles_list:
                parent_d = os.path.dirname(fp)
                placed = False
                for cluster in clusters:
                    try:
                        cand_common = os.path.commonpath([cluster["root"], parent_d])
                    except ValueError:
                        cand_common = ""
                    if cand_common and _is_valid_cluster_root(cand_common, cluster["root"], parent_d):
                        cluster["root"] = cand_common
                        cluster["files"].append((fp, sz))
                        placed = True
                        break
                if not placed:
                    clusters.append({"root": parent_d, "files": [(fp, sz)]})
            return [(c["root"], c["files"]) for c in clusters]

        ludu_targets = []
        ludu_plan = []
        total_files = 0
        total_bytes = 0
        skipped_games = []

        for gname in sorted(raw_games):
            ginfo = raw_games[gname]
            if not isinstance(ginfo, dict):
                continue
            decision = str(ginfo.get("decision") or "")
            files_map = ginfo.get("files") if isinstance(ginfo.get("files"), dict) else {}
            if decision.lower() == "ignored":
                continue
            if ginfo.get("registry") or re.sub(r"[^a-z0-9]+", "", str(gname).lower()) in registry_keys:
                skipped_games.append({
                    "name": str(gname),
                    "reason": "This game keeps saves in the Windows registry, which cannot be backed up first. "
                              "Restore it in Ludusavi itself.",
                })
                continue
            if not files_map:
                skipped_games.append({"name": str(gname), "reason": "Ludusavi listed no save files for this game."})
                continue

            lbl_tok = re.sub(r"[^a-z0-9]+", "", str(gname).lower())
            if lbl_tok and len(lbl_tok) >= 4:
                for rp in running_procs:
                    rp_clean = re.sub(r"[^a-z0-9]+", "", rp)
                    if rp_clean and rp_clean == lbl_tok:
                        raise ValueError(f"Cannot restore while {gname} ({rp}) is running.")

            validated_files = []
            for raw_dest_fp, fmeta in sorted(files_map.items()):
                if not isinstance(fmeta, dict) or str(fmeta.get("decision") or "").lower() == "ignored":
                    continue
                eff_dest = str(raw_dest_fp)
                _assert_safe_dest(eff_dest)
                parent_root = os.path.dirname(eff_dest)
                _assert_safe_dest(parent_root)
                _assert_no_reparse_or_escape(parent_root, eff_dest)
                if _safe_islink(eff_dest):
                    raise ValueError(f"{eff_dest} is a link to another place, so nothing was restored there.")
                f_sz = max(0, int(fmeta.get("bytes") or 0))
                validated_files.append((eff_dest, f_sz))
                total_files += 1
                total_bytes += f_sz

            if validated_files:
                root_clusters = _partition_files_by_safe_root(validated_files)
                for cluster_root, cluster_files in root_clusters:
                    ludu_plan.append((str(gname), cluster_root, cluster_files))
                    ludu_targets.append({
                        "label": str(gname),
                        "target_path": cluster_root,
                        "files": len(cluster_files),
                    })

        if total_files == 0:
            why = " Skipped: " + "; ".join(f"{g['name']}: {g['reason']}" for g in skipped_games) if skipped_games else ""
            raise ValueError("Ludusavi preview found zero restorable save files in ludusavi_latest." + why)

        if dry_run:
            print(json.dumps({
                "ok": True,
                "dry_run": True,
                "engine": "ludusavi",
                "snapshot_id": snap_id,
                "backup_dir": backup_dir,
                "targets": ludu_targets,
                "skipped_games": skipped_games,
                "total_files": total_files,
                "total_bytes": total_bytes,
                "safety_steps": [
                    "Confirm no games or emulators are currently running",
                    "Validate every destination save path via Ludusavi --preview",
                    "Create a mandatory pre_restore_<timestamp> backup of current local saves first",
                    "Execute Ludusavi restore into validated user save folders",
                ],
            }))
            sys.exit(0)

        pre_id = _unique_pre_restore_name(backup_dir)
        pre_dir = os.path.join(backup_dir, pre_id)
        os.makedirs(pre_dir, exist_ok=True)
        pre_folders_meta = []
        pre_total_files = 0
        pre_total_bytes = 0
        _require_free_space(pre_dir, sum(
            os.path.getsize(fp) for _g, _r, vf in ludu_plan for fp, _sz in vf if _safe_isfile(fp)
        ))

        for idx, (gname, common_root, vfiles) in enumerate(ludu_plan):
            safe_key = re.sub(r"[^A-Za-z0-9._-]+", "_", gname).strip("_") or f"target_{idx}"
            pre_key = f"{idx}_{safe_key}"
            pre_file_records = []
            created_records = []
            game_ex_bytes = 0
            for dest_fp, _expected_sz in vfiles:
                if not os.path.lexists(dest_fp):
                    created_records.append({"rel_path": os.path.relpath(dest_fp, common_root).replace("\\", "/")})
                if _safe_isfile(dest_fp) and not _safe_islink(dest_fp):
                    try:
                        rel_cur = os.path.relpath(dest_fp, common_root).replace("\\", "/")
                        if rel_cur.startswith("../") or rel_cur in ("", ".", ".."):
                            rel_cur = os.path.basename(dest_fp)
                    except ValueError:
                        rel_cur = os.path.basename(dest_fp)
                    pre_sub = os.path.join(pre_dir, pre_key)
                    pre_dst = os.path.join(pre_sub, *rel_cur.split("/"))
                    os.makedirs(os.path.dirname(pre_dst), exist_ok=True)
                    shutil.copy2(dest_fp, pre_dst)
                    cur_sz = int(os.path.getsize(pre_dst))
                    pre_sha = _sha256_file(pre_dst)
                    pre_file_records.append({"rel_path": rel_cur, "bytes": cur_sz, "sha256": pre_sha})
                    game_ex_bytes += cur_sz
            pre_folders_meta.append({
                "label": gname,
                "folder_key": pre_key,
                "source_path": common_root,
                "file_count": len(pre_file_records),
                "total_bytes": game_ex_bytes,
                "files": pre_file_records,
                "created_files": created_records,
            })
            pre_total_files += len(pre_file_records)
            pre_total_bytes += game_ex_bytes

        pre_manifest = {
            "snapshot_id": pre_id,
            "kind": "pre_restore",
            "restoring_snapshot_id": snap_id,
            "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "total_games": len(pre_folders_meta),
            "total_files": pre_total_files,
            "total_bytes": pre_total_bytes,
            "folders": pre_folders_meta,
        }
        _write_pre_manifest(pre_dir, pre_manifest)
        _assert_nothing_running()

        # Only games whose files were checked and backed up above are named, so nothing else can be replaced.
        saved_note = f"(pre-restore safety backup preserved as {pre_id} in {pre_dir})"
        planned_names = sorted({g for g, _root, _files in ludu_plan})
        batches = [[]]
        for g in planned_names:
            # Windows limits a command line to about 32,000 characters.
            if batches[-1] and sum(len(x) + 3 for x in batches[-1]) + len(g) > 20000:
                batches.append([])
            batches[-1].append(g)
        for batch in batches:
            try:
                apply_proc = _sp.run(
                    [ludusavi_exe, "restore", "--path", backup_dir, "--api", "--force", "--", *batch],
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    capture_output=True,
                    timeout=1800,
                )
            except (OSError, _sp.TimeoutExpired) as exc:
                raise RuntimeError(f"Ludusavi did not finish the restore: {exc} {saved_note}") from exc
            if apply_proc.returncode != 0:
                apply_err = (apply_proc.stderr or apply_proc.stdout or "Ludusavi restore failed.").strip()[:300]
                raise RuntimeError(f"{apply_err} {saved_note}")
            try:
                applied = json.loads(apply_proc.stdout).get("games") or {}
            except (ValueError, AttributeError):
                applied = {}
            extra = sorted(set(applied) - set(batch))
            if extra:
                raise RuntimeError(f"Ludusavi also restored games that were not selected: {', '.join(extra)} {saved_note}")
        missing = [fp for _g, _root, vf in ludu_plan for fp, _sz in vf if not _safe_isfile(fp)]
        if missing:
            raise RuntimeError(f"Ludusavi did not restore {len(missing)} file(s), including {missing[0]} {saved_note}")

        # Remember what this restore added, so undoing it can remove exactly those files again.
        for pf in pre_folders_meta:
            for rec in pf["created_files"]:
                rec["sha256"] = _sha256_file(os.path.join(pf["source_path"], *rec["rel_path"].split("/")))
        _write_pre_manifest(pre_dir, pre_manifest)

        print(json.dumps({
            "ok": True,
            "dry_run": False,
            "engine": "ludusavi",
            "snapshot_id": snap_id,
            "pre_restore_snapshot_id": pre_id,
            "pre_restore_dir": pre_dir,
            "restored_files": total_files,
            "restored_bytes": total_bytes,
            "targets": ludu_targets,
            "skipped_games": skipped_games,
        }))
        sys.exit(0)
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        sys.exit(0)

snap_path = os.path.join(backup_dir, snap_id)
if not os.path.exists(snap_path) or _safe_islink(snap_path):
    print(json.dumps({"ok": False, "error": f"Save snapshot not found: {snap_id}"}))
    sys.exit(0)

try:
    is_zip = os.path.isfile(snap_path) and snap_id.lower().endswith(".zip")
    if is_zip:
        with zipfile.ZipFile(snap_path, "r") as zf:
            if "_ally_snapshot_manifest.json" not in zf.namelist():
                raise ValueError("Zip save archive is missing _ally_snapshot_manifest.json.")
            manifest = json.loads(zf.read("_ally_snapshot_manifest.json").decode("utf-8"))
    else:
        manifest_file = os.path.join(snap_path, "snapshot_manifest.json")
        if not os.path.isfile(manifest_file):
            raise ValueError(f"Snapshot {snap_id} is missing snapshot_manifest.json.")
        with open(manifest_file, "r", encoding="utf-8") as mfh:
            manifest = json.loads(mfh.read())

    folders = manifest.get("folders")
    if not isinstance(folders, list) or not folders:
        raise ValueError(f"Snapshot {snap_id} contains no restorable save folders.")
    if only_games is not None:
        absent = [n for n in only_games if n not in {str(f.get("label") or "") for f in folders}]
        if absent:
            raise ValueError(f"{absent[0]} is not in this backup.")
        folders = [f for f in folders if str(f.get("label") or "") in only_games]

    for fm in folders:
        lbl_tok = re.sub(r"[^a-z0-9]+", "", str(fm.get("label") or "").lower())
        if lbl_tok and len(lbl_tok) >= 4:
            for rp in running_procs:
                rp_clean = re.sub(r"[^a-z0-9]+", "", rp)
                if rp_clean and rp_clean == lbl_tok:
                    raise ValueError(f"Cannot restore while {fm.get('label')} ({rp}) is running.")

    restore_plan = []
    # Backups of chosen files may come from a folder that holds much more, such as a whole game.
    listed_only = set()
    target_summaries = []
    undo_removals = []
    kept_files = []
    total_files = 0
    total_bytes = 0

    zf_ctx = zipfile.ZipFile(snap_path, "r") if is_zip else None
    try:
        for fm in folders:
            label = str(fm.get("label") or "Saves")
            fkey = str(fm.get("folder_key") or "")
            raw_src_target = overrides.get(label) or overrides.get(fkey) or str(fm.get("source_path") or "")
            _assert_safe_dest(raw_src_target)
            if _safe_islink(raw_src_target):
                raise ValueError(f"{raw_src_target} is a link to another place, so nothing was restored there.")

            f_list = fm.get("files")
            if not isinstance(f_list, list):
                raise ValueError(f"Invalid file list in snapshot folder {label}.")

            folder_entries = []
            for fentry in f_list:
                rel_p = str(fentry.get("rel_path") or "")
                segs = _assert_safe_rel(rel_p)
                exp_sha = str(fentry.get("sha256") or "").strip().lower()
                if not re.fullmatch(r"[0-9a-f]{64}", exp_sha):
                    raise ValueError(f"A file in this backup is damaged ({rel_p}), so the restore was stopped.")
                dest_file = os.path.join(raw_src_target, *segs)
                _assert_safe_dest(dest_file)
                _assert_no_reparse_or_escape(raw_src_target, dest_file)
                if _safe_islink(dest_file):
                    raise ValueError(f"{dest_file} is a link to another place, so nothing was restored there.")

                if is_zip:
                    arc_name = str(fentry.get("arcname") or f"{fkey}/{rel_p}")
                    _assert_safe_rel(arc_name)
                    with zf_ctx.open(arc_name) as arc_fh:
                        act_sha = _sha256_stream(arc_fh)
                    arc_size = int(zf_ctx.getinfo(arc_name).file_size)
                    if act_sha != exp_sha:
                        raise ValueError(f"A file in this backup is damaged ({arc_name}), so the restore was stopped.")
                    folder_entries.append(("zip", arc_name, dest_file, exp_sha, arc_size))
                    total_bytes += arc_size
                else:
                    if not fkey or "/" in fkey or "\\" in fkey or fkey in (".", ".."):
                        raise ValueError(f"Invalid folder_key in snapshot: {fkey!r}")
                    src_blob_p = os.path.join(snap_path, fkey, *segs)
                    if not os.path.isfile(src_blob_p) or _safe_islink(src_blob_p):
                        raise ValueError(f"Snapshot file missing on disk: {rel_p}")
                    act_sha = _sha256_file(src_blob_p).lower()
                    if act_sha != exp_sha:
                        raise ValueError(f"A file in this backup is damaged ({rel_p}), so the restore was stopped.")
                    sz = int(os.path.getsize(src_blob_p))
                    folder_entries.append(("file", src_blob_p, dest_file, exp_sha, sz))
                    total_bytes += sz
                total_files += 1

            # Undoing an earlier restore: files it added are removed again, but only if unchanged since.
            for crec in (fm.get("created_files") or []):
                c_rel = str(crec.get("rel_path") or "")
                c_path = os.path.join(raw_src_target, *_assert_safe_rel(c_rel))
                _assert_safe_dest(c_path)
                _assert_no_reparse_or_escape(raw_src_target, c_path)
                if not _safe_isfile(c_path) or _safe_islink(c_path):
                    continue
                if crec.get("sha256") and _sha256_file(c_path) == str(crec["sha256"]).lower():
                    undo_removals.append((raw_src_target, c_path))
                else:
                    kept_files.append(c_path)

            if fm.get("only_listed_files") is True:
                listed_only.add(len(restore_plan))
            restore_plan.append((label, fkey, raw_src_target, folder_entries))
            target_summaries.append({
                "label": label,
                "target_path": raw_src_target,
                "files": len(folder_entries),
            })

        if dry_run:
            print(json.dumps({
                "ok": True,
                "dry_run": True,
                "snapshot_id": snap_id,
                "backup_dir": backup_dir,
                "targets": target_summaries,
                "files_to_remove": [p for _r, p in undo_removals],
                "kept_files": kept_files,
                "total_files": total_files,
                "total_bytes": total_bytes,
                "safety_steps": [
                    "Confirm no games or emulators are currently running",
                    "Verify SHA-256 integrity of every file in the selected snapshot",
                    "Create a mandatory pre_restore_<timestamp> backup of current local saves first",
                    "Stage and atomically replace save files",
                ],
            }))
            sys.exit(0)

        pre_id = _unique_pre_restore_name(backup_dir)
        pre_dir = os.path.join(backup_dir, pre_id)
        os.makedirs(pre_dir, exist_ok=True)
        pre_folders_meta = []
        pre_total_files = 0
        pre_total_bytes = 0
        backed_up = {}

        def _files_to_keep_safe(idx):
            _l, _k, t_root, t_entries = restore_plan[idx]
            if idx not in listed_only:
                return _scan_tree(t_root)
            wanted = {e[2] for e in t_entries} | {p for r_root, p in undo_removals if r_root == t_root}
            rows = [
                (p, os.path.relpath(p, t_root).replace(os.sep, "/"), int(os.path.getsize(p)))
                for p in sorted(wanted) if _safe_isfile(p) and not _safe_islink(p)
            ]
            return rows, sum(r[2] for r in rows)

        _require_free_space(pre_dir, total_bytes + sum(_files_to_keep_safe(i)[1] for i in range(len(restore_plan))))

        for idx, (label, _orig_key, target_root, r_entries) in enumerate(restore_plan):
            safe_key = re.sub(r"[^A-Za-z0-9._-]+", "_", label).strip("_") or f"target_{idx}"
            pre_key = f"{idx}_{safe_key}"
            existing_files, ex_bytes = _files_to_keep_safe(idx)
            pre_file_records = []
            if existing_files:
                pre_sub = os.path.join(pre_dir, pre_key)
                os.makedirs(pre_sub, exist_ok=True)
                for cur_full, cur_rel, cur_sz in existing_files:
                    pre_dst = os.path.join(pre_sub, *cur_rel.split("/"))
                    os.makedirs(os.path.dirname(pre_dst), exist_ok=True)
                    shutil.copy2(cur_full, pre_dst)
                    pre_sha = _sha256_file(pre_dst)
                    backed_up[os.path.normcase(os.path.abspath(cur_full))] = pre_dst
                    pre_file_records.append({"rel_path": cur_rel, "bytes": cur_sz, "sha256": pre_sha})
            pre_folders_meta.append({
                "label": label,
                "folder_key": pre_key,
                "source_path": target_root,
                "only_listed_files": idx in listed_only,
                "file_count": len(pre_file_records),
                "total_bytes": ex_bytes,
                "files": pre_file_records,
                "created_files": [
                    {"rel_path": os.path.relpath(d_fp, target_root).replace(os.sep, "/"), "sha256": e_sha}
                    for _k, _v, d_fp, e_sha, _s in r_entries
                    if not os.path.lexists(d_fp)
                ],
            })
            pre_total_files += len(pre_file_records)
            pre_total_bytes += ex_bytes

        pre_manifest = {
            "snapshot_id": pre_id,
            "kind": "pre_restore",
            "restoring_snapshot_id": snap_id,
            "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "total_games": len(pre_folders_meta),
            "total_files": pre_total_files,
            "total_bytes": pre_total_bytes,
            "folders": pre_folders_meta,
        }
        _write_pre_manifest(pre_dir, pre_manifest)

        pid = os.getpid()
        staged_swaps = []
        prior_snapshots = []
        stage_seq = 0
        try:
            for _label, _fkey, troot, f_entries in restore_plan:
                for src_kind, src_val, dest_file, exp_sha, _sz in f_entries:
                    _assert_no_reparse_or_escape(troot, dest_file)
                    if _safe_islink(dest_file) or _safe_isdir(dest_file):
                        raise ValueError(f"{dest_file} is a folder or a link, so the backup can't replace it.")
                    os.makedirs(os.path.dirname(dest_file), exist_ok=True)
                    _assert_no_reparse_or_escape(troot, dest_file)
                    tmp_p = _safe_temp_sibling(dest_file, f".ally_restore.{pid}.{stage_seq}.tmp")
                    stage_seq += 1
                    staged_swaps.append((tmp_p, dest_file))
                    if src_kind == "zip":
                        with zf_ctx.open(src_val) as rfh, open(tmp_p, "wb") as wfh:
                            shutil.copyfileobj(rfh, wfh, 1024 * 1024)
                            wfh.flush()
                            os.fsync(wfh.fileno())
                    else:
                        shutil.copy2(src_val, tmp_p)
                    if _sha256_file(tmp_p).lower() != exp_sha:
                        raise ValueError(f"{dest_file} was not copied correctly, so the restore was stopped.")

            _assert_nothing_running()
            removal_steps = [(None, c_path) for _root, c_path in undo_removals]
            for tmp_p, dest_file in staged_swaps + removal_steps:
                prev_copy = None
                prev_mode = None
                if os.path.lexists(dest_file):
                    prev_copy = backed_up.get(os.path.normcase(os.path.abspath(dest_file)))
                    if prev_copy is None:
                        raise RuntimeError(f"{dest_file} is not in the safety backup, so it was not replaced.")
                    try:
                        prev_mode = os.lstat(dest_file).st_mode
                        os.chmod(dest_file, stat.S_IWRITE | stat.S_IRUSR)
                    except OSError:
                        pass
                prior_snapshots.append((dest_file, prev_copy, prev_mode))
                if tmp_p is None:
                    os.remove(dest_file)
                else:
                    os.replace(tmp_p, dest_file)
        except BaseException as swap_exc:
            not_rolled_back = []
            for tmp_p, _ in staged_swaps:
                if os.path.isfile(tmp_p):
                    try:
                        os.chmod(tmp_p, stat.S_IWRITE | stat.S_IRUSR)
                    except OSError:
                        pass
                    try:
                        os.remove(tmp_p)
                    except OSError:
                        pass
            for dest_file, prev_copy, prev_mode in reversed(prior_snapshots):
                try:
                    if prev_copy is None:
                        if os.path.isfile(dest_file) and not _safe_islink(dest_file):
                            try:
                                os.chmod(dest_file, stat.S_IWRITE | stat.S_IRUSR)
                            except OSError:
                                pass
                            os.remove(dest_file)
                    else:
                        if os.path.isfile(dest_file) and not _safe_islink(dest_file):
                            try:
                                os.chmod(dest_file, stat.S_IWRITE | stat.S_IRUSR)
                            except OSError:
                                pass
                        rb_tmp = _safe_temp_sibling(dest_file, f".ally_rb.{pid}.tmp")
                        try:
                            with open(prev_copy, "rb") as pcfh, open(rb_tmp, "wb") as rbfh:
                                shutil.copyfileobj(pcfh, rbfh, 1024 * 1024)
                                rbfh.flush()
                                os.fsync(rbfh.fileno())
                            os.replace(rb_tmp, dest_file)
                            if prev_mode is not None:
                                try:
                                    os.chmod(dest_file, prev_mode & 0o777)
                                except OSError:
                                    pass
                        finally:
                            if os.path.isfile(rb_tmp):
                                try:
                                    os.chmod(rb_tmp, stat.S_IWRITE | stat.S_IRUSR)
                                except OSError:
                                    pass
                                try:
                                    os.remove(rb_tmp)
                                except OSError:
                                    pass
                except OSError:
                    not_rolled_back.append(dest_file)
            still = f" {len(not_rolled_back)} file(s) could not be put back, including {not_rolled_back[0]}." if not_rolled_back else ""
            raise RuntimeError(
                f"{swap_exc}{still} (pre-restore safety backup preserved as {pre_id} in {pre_dir})"
            ) from swap_exc

        print(json.dumps({
            "ok": True,
            "dry_run": False,
            "snapshot_id": snap_id,
            "pre_restore_snapshot_id": pre_id,
            "pre_restore_dir": pre_dir,
            "restored_files": total_files,
            "restored_bytes": total_bytes,
            "targets": target_summaries,
            "removed_files": [p for _r, p in undo_removals],
            "kept_files": kept_files,
        }))
    finally:
        if zf_ctx is not None:
            zf_ctx.close()
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
    sys.exit(0)
""" % (  # noqa: UP031
        json.dumps(backup_target),
        json.dumps(safe_snap_id),
        repr(bool(dry_run)),
        json.dumps(clean_overrides),
        repr(None if only_games is None else [str(name) for name in only_games]),
        json.dumps(sorted(running_names)),
        json.dumps(pre_restore_id),
        json.dumps(_RUNNING_PROCESS_QUERY),
        json.dumps(sorted(KNOWN_GAME_AND_EMULATOR_PROCESSES)),
        json.dumps(EMULATOR_PROCESS_PREFIXES),
        json.dumps(_STORE_UTILITY_PROCESSES),
    )
    )

    lease = contextlib.nullcontext() if dry_run else device_operation(transport, "saves.restore")
    with lease:
        res = transport.run_python(py, timeout=timeout)
    if not dry_run:
        assert_remote_answer(
            res,
            "restore",
            f"Your previous saves are in the backup named {pre_restore_id} if it reached that step. "
            "Check the snapshot list before trying again.",
        )
    out = parse_remote_json_result(res, "Save snapshot restore failed.", require_ok=True)
    for key in ("total_files", "total_bytes") if dry_run else ("restored_files", "restored_bytes"):
        json_int(out.get(key), key)
    out["warnings"] = [f"{g['name']} was not restored. {g['reason']}" for g in out.get("skipped_games") or []]
    if out.get("kept_files"):
        out["warnings"].append(
            f"{len(out['kept_files'])} file(s) added by the earlier restore have changed since, so they were kept."
        )
    return out


def parse_remotecache_vdf_pending(vdf_text: str, *, appid_hint: str = "", source_path: str = "") -> list[dict[str, str]]:
    """Extract pending or conflicted Steam Cloud entries from a ``remotecache.vdf`` document."""
    cleaned = re.sub(r"(?m)^\s*//.*$", "", (vdf_text or "").lstrip("\ufeff"))
    tokens = re.findall(r'"((?:\\.|[^"\\\r\n])*)"|(\{)|(\})', cleaned)
    if not tokens:
        return []

    pos = [0]

    def _blk(expect_close: bool = False) -> dict[str, Any]:
        obj: dict[str, Any] = {}
        while pos[0] < len(tokens):
            s, ob, cb = tokens[pos[0]]
            if cb:
                if not expect_close:
                    break
                pos[0] += 1
                return obj
            if ob:
                pos[0] += 1
                continue
            k = s.replace("\\\\", "\\").replace('\\"', '"')
            pos[0] += 1
            if pos[0] >= len(tokens):
                break
            ns, nob, ncb = tokens[pos[0]]
            if nob:
                pos[0] += 1
                obj[k] = _blk(expect_close=True)
            elif ncb:
                break
            else:
                obj[k] = ns.replace("\\\\", "\\").replace('\\"', '"')
                pos[0] += 1
        return obj

    parsed = _blk(expect_close=False)
    if not parsed:
        return []

    root_key = next(iter(parsed.keys()), "")
    appid = appid_hint or (root_key if root_key.isdigit() else "")
    entries_block = parsed.get(root_key) if isinstance(parsed.get(root_key), dict) else parsed

    state_labels = {
        "2": "in_progress",
        "3": "pending_upload",
        "4": "pending_download",
        "5": "conflict",
        "6": "error",
    }
    redacted_source = re.sub(
        r"([\\/])userdata([\\/])(?!<uid>[\\/])[^\\/]+([\\/])",
        r"\1userdata\2<uid>\3",
        source_path,
        flags=re.IGNORECASE,
    )
    pending: list[dict[str, str]] = []
    for file_key, meta in entries_block.items():
        if not isinstance(meta, dict):
            continue
        sync_val = ""
        for mk, mv in meta.items():
            if str(mk).lower() == "syncstate":
                sync_val = str(mv).strip()
                break
        if sync_val and sync_val not in ("0", "1"):
            pending.append({
                "appid": appid,
                "file": str(file_key),
                "sync_state": sync_val,
                "sync_label": state_labels.get(sync_val, sync_val),
                "remotecache_path": redacted_source,
            })
    return pending


def check_cloud_save_sync_health(
    transport: HandheldTransport,
    *,
    preferred_data_root: str = "",
    steam_path_override: str = "",
    timeout: int = 20,
) -> dict:
    """Inspect Steam ``userdata/*/remotecache.vdf`` pending ``SyncState`` entries and ``GamingServices`` status (100% read-only)."""
    steam_path = steam_path_override.strip()
    if not steam_path:
        env = discover_environment(transport, preferred_data_root=preferred_data_root, timeout=timeout)
        steam_path = env.steam_path

    py = SERVICE_STATE_REMOTE_SNIPPET + r"""
import json, os

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

def _safe_isfile(p):
    try:
        return bool(p and os.path.isfile(p))
    except OSError:
        return False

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

steam_root = %s
rc_files = []
if steam_root and _safe_isdir(steam_root) and not _safe_islink(steam_root):
    ud = os.path.join(steam_root, "userdata")
    if _safe_isdir(ud) and not _safe_islink(ud):
        try:
            real_ud = os.path.normcase(os.path.realpath(ud))
        except OSError:
            real_ud = ""
        seen = set()
        if real_ud:
            try:
                uid_entries = sorted(os.scandir(ud), key=lambda e: e.name)
            except OSError:
                uid_entries = []
            for uid_ent in uid_entries:
                uid_p = uid_ent.path
                if _safe_islink(uid_p) or not _safe_isdir(uid_p):
                    continue
                candidates = [
                    (
                        os.path.join(uid_p, "remotecache.vdf"),
                        "",
                        os.path.join(ud, "<uid>", "remotecache.vdf"),
                    )
                ]
                try:
                    app_entries = sorted(os.scandir(uid_p), key=lambda e: e.name)
                except OSError:
                    app_entries = []
                for app_ent in app_entries:
                    app_p = app_ent.path
                    if _safe_islink(app_p) or not _safe_isdir(app_p):
                        continue
                    appid_hint = app_ent.name if app_ent.name.isdigit() else ""
                    redacted_p = os.path.join(ud, "<uid>", app_ent.name, "remotecache.vdf")
                    candidates.append((os.path.join(app_p, "remotecache.vdf"), appid_hint, redacted_p))
                for fp, appid_hint, redacted_p in candidates:
                    if not _safe_isfile(fp) or _safe_islink(fp):
                        continue
                    try:
                        real_fp = os.path.normcase(os.path.realpath(fp))
                        if os.path.commonpath([real_ud, real_fp]) != real_ud or real_fp == real_ud:
                            continue
                    except (OSError, ValueError):
                        continue
                    if real_fp in seen:
                        continue
                    seen.add(real_fp)
                    try:
                        with open(fp, "r", encoding="utf-8", errors="replace") as rfh:
                            rc_files.append({"path": redacted_p, "appid": appid_hint, "content": rfh.read(262144)})
                    except OSError:
                        continue

gs_state = ally_service_state("GamingServices")
print(json.dumps({
    "steam_path": steam_root,
    "remotecache_docs": rc_files,
    "gaming_services_state": gs_state,
}))
""" % json.dumps(steam_path)  # noqa: UP031

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return {
            "ok": False,
            "read_only": True,
            "error": (res.stderr or "Could not query cloud save sync state.").strip(),
            "steam_cloud": {"pending_count": 0, "pending_entries": [], "all_synced": False},
            "xbox_cloud": {"gaming_services_state": "Unknown", "gaming_services_running": False},
            "advisories": [],
        }

    raw = json.loads(res.stdout)
    docs = raw.get("remotecache_docs") if isinstance(raw.get("remotecache_docs"), list) else []
    pending_all: list[dict[str, str]] = []
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        pending_all.extend(
            parse_remotecache_vdf_pending(
                str(doc.get("content") or ""),
                appid_hint=str(doc.get("appid") or ""),
                source_path=str(doc.get("path") or ""),
            )
        )

    gs_state = str(raw.get("gaming_services_state") or "Unknown")
    advisories: list[str] = []
    if pending_all:
        advisories.append(
            f"Steam has not finished syncing {len(pending_all)} save {'file' if len(pending_all) == 1 else 'files'}. "
            "Open Steam while connected to Wi-Fi before you switch devices."
        )
    if gs_state == "Stopped":
        advisories.append(
            "Windows GamingServices is currently stopped. Open the Xbox app before going offline if you rely on Xbox Cloud Saves."
        )

    return {
        "ok": True,
        "read_only": True,
        "steam_cloud": {
            "steam_path": str(raw.get("steam_path") or steam_path),
            "remotecache_files_scanned": len(docs),
            "pending_count": len(pending_all),
            "pending_entries": pending_all,
            "all_synced": len(pending_all) == 0,
        },
        "xbox_cloud": {
            "gaming_services_state": gs_state,
            "gaming_services_running": gs_state == "Running",
        },
        "advisories": advisories,
    }
