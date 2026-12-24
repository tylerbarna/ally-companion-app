"""Read-only EmuDeck integrity & Syncthing save-conflict auditor plus on-demand save backup."""

from __future__ import annotations

import json
from typing import Any

from ..discovery.paths import (
    discover_environment,
    parse_emudeck_settings_ps1,
    parse_es_de_settings_xml,
)
from ..safety import (
    SafetyViolationError,
    assert_safe_windows_target,
    join_remote_target_path,
    json_int,
    parse_remote_json_result,
)
from ..transport.base import HandheldTransport

# Large memory-card collections on microSD take a while; a lost connection is detected separately.
SAVE_BACKUP_TIMEOUT_SECONDS = 3600


# Runs on the handheld. Shared by the EmuDeck page and the save backup so both report the same way.
REMOTE_SAVE_COPY_SNIPPET = r"""
import datetime, errno, hashlib, json, os, shutil, tempfile, time, zipfile

FREE_SPACE_MARGIN_BYTES = 256 * 1024 * 1024

def _is_dir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError:
        return False

def _is_link(p):
    try:
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _scan_save_tree(root, skipped, links):
    # Returns [(path, relative path, size)]; anything that cannot be backed up is named in skipped or links.
    files = []
    if not _is_dir(root) or _is_link(root):
        return files, 0
    def on_err(err):
        skipped.append({"path": str(getattr(err, "filename", "") or root), "reason": str(err)})
    for r, dnames, fnames in os.walk(root, onerror=on_err):
        for d in sorted(dnames):
            if _is_link(os.path.join(r, d)):
                links.append(os.path.join(r, d))
        dnames[:] = sorted(d for d in dnames if not _is_link(os.path.join(r, d)))
        for fn in sorted(fnames):
            full = os.path.join(r, fn)
            if _is_link(full):
                links.append(full)
                continue
            try:
                sz = int(os.stat(full).st_size)
            except OSError as exc:
                skipped.append({"path": full, "reason": str(exc)})
                continue
            files.append((full, os.path.relpath(full, root).replace(os.sep, "/"), sz))
    return files, sum(f[2] for f in files)

def _copy_stable(src, open_target):
    # Copies src while hashing exactly the bytes copied; starts over if the file changed underneath.
    for attempt in range(3):
        before = os.stat(src)
        h = hashlib.sha256()
        total = 0
        with open(src, "rb") as rfh, open_target() as wfh:
            while True:
                buf = rfh.read(1024 * 1024)
                if not buf:
                    break
                h.update(buf)
                wfh.write(buf)
                total += len(buf)
        after = os.stat(src)
        if (before.st_size, before.st_mtime_ns) == (after.st_size, after.st_mtime_ns) and total == after.st_size:
            return total, h.hexdigest()
        time.sleep(0.2 * (attempt + 1))
    raise OSError("the file kept changing while it was being copied; close the game or emulator using it")

def _require_free_space(folder, needed):
    free = shutil.disk_usage(folder).free
    if free < needed + FREE_SPACE_MARGIN_BYTES:
        raise OSError(
            f"Not enough free space for the save backup: {needed / 1e6:,.0f} MB needed plus a safety margin, {free / 1e6:,.0f} MB free."
        )

def _unique_stamp_name(parent_dir, prefix, suffix=""):
    base_stamp = datetime.datetime.now().astimezone().strftime("%Y%m%d_%H%M%S")
    cand = f"{prefix}_{base_stamp}{suffix}"
    idx = 1
    while os.path.exists(os.path.join(parent_dir, cand)) or os.path.exists(os.path.join(parent_dir, cand + ".part")):
        cand = f"{prefix}_{base_stamp}_{idx}{suffix}"
        idx += 1
    return cand

def backup_emudeck_zip(emu_roots, backup_dir, is_dry_run):
    # Returns None when there are no EmuDeck saves.
    skipped = []
    links = []
    items = []
    seen = set()
    for er in emu_roots:
        saves_dir = os.path.join(er, "saves") if er else ""
        if not er or _is_link(er) or not _is_dir(saves_dir) or _is_link(saves_dir):
            continue
        key = os.path.normcase(os.path.realpath(saves_dir))
        if key in seen:
            continue
        seen.add(key)
        files, tot_b = _scan_save_tree(saves_dir, skipped, links)
        if files:
            items.append((saves_dir, files, tot_b))
    out = {
        "snapshot_id": "",
        "zip_path": "",
        "sources": [x[0] for x in items],
        "files": sum(len(x[1]) for x in items),
        "bytes": sum(x[2] for x in items),
        "skipped_files": skipped,
        "skipped_links": links,
    }
    if not items and not skipped and not links:
        return None
    if is_dry_run or not items:
        return out

    os.makedirs(backup_dir, exist_ok=True)
    _require_free_space(backup_dir, out["bytes"])
    snap_id = _unique_stamp_name(backup_dir, "EmuDeckSaves", ".zip")
    zip_path = os.path.join(backup_dir, snap_id)
    part_path = zip_path + ".part"
    folders = []
    try:
        with zipfile.ZipFile(part_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for idx, (saves_dir, files, _tot) in enumerate(items):
                folder_key = f"emudeck_{idx}"
                entries = []
                for full, rel, _sz in files:
                    arc_name = f"{folder_key}/{rel}"
                    with tempfile.TemporaryDirectory(prefix="ally_save_") as tmp_dir:
                        tmp_copy = os.path.join(tmp_dir, "copy")
                        try:
                            size, digest = _copy_stable(full, lambda: open(tmp_copy, "wb"))
                            info = zipfile.ZipInfo.from_file(full, arc_name, strict_timestamps=False)
                        except OSError as exc:
                            if exc.errno == errno.ENOSPC:
                                raise
                            skipped.append({"path": full, "reason": str(exc)})
                            continue
                        info.compress_type = zipfile.ZIP_DEFLATED
                        info.file_size = size
                        with open(tmp_copy, "rb") as rfh, zf.open(info, "w", force_zip64=True) as wfh:
                            shutil.copyfileobj(rfh, wfh, 1024 * 1024)
                    entries.append({"rel_path": rel, "arcname": arc_name, "bytes": size, "sha256": digest})
                if entries:
                    folders.append({
                        "label": f"EmuDeck Saves ({os.path.dirname(saves_dir)})",
                        "folder_key": folder_key,
                        "source_path": saves_dir,
                        "file_count": len(entries),
                        "total_bytes": sum(e["bytes"] for e in entries),
                        "systems": sorted({e["rel_path"].split("/", 1)[0] for e in entries}),
                        "files": entries,
                    })
            out["sources"] = [f["source_path"] for f in folders]
            out["files"] = sum(f["file_count"] for f in folders)
            out["bytes"] = sum(f["total_bytes"] for f in folders)
            zf.writestr("_ally_snapshot_manifest.json", json.dumps({
                "snapshot_id": snap_id,
                "kind": "emudeck_zip",
                "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "total_games": sum(max(1, len(f["systems"])) for f in folders),
                "total_files": out["files"],
                "total_bytes": out["bytes"],
                "skipped_files": skipped,
                "folders": folders,
            }, indent=2) + "\n")
        if not folders:
            return out
        with zipfile.ZipFile(part_path, "r") as check:
            for folder in folders:
                for e in folder["files"]:
                    h = hashlib.sha256()
                    with check.open(e["arcname"]) as rfh:
                        for buf in iter(lambda: rfh.read(1024 * 1024), b""):
                            h.update(buf)
                    if h.hexdigest() != e["sha256"]:
                        raise OSError(f"The new backup archive failed verification at {e['arcname']}.")
        with open(part_path, "rb+") as fh:
            os.fsync(fh.fileno())
        os.replace(part_path, zip_path)
    finally:
        if os.path.exists(part_path):
            os.remove(part_path)
    out["snapshot_id"] = snap_id
    out["zip_path"] = zip_path
    return out
"""


def describe_incomplete_backup(skipped_files: list[dict[str, Any]], snapshot_label: str) -> str:
    """Explain, in one message, which files a backup could not include."""
    shown = "; ".join(f"{s.get('path')} ({s.get('reason')})" for s in skipped_files[:5])
    more = f" and {len(skipped_files) - 5} more" if len(skipped_files) > 5 else ""
    kept = f" Everything else was saved as {snapshot_label}." if snapshot_label else " No backup was written."
    return f"This backup is incomplete: {len(skipped_files)} item(s) could not be read: {shown}{more}.{kept}"


def linked_items_warning(skipped_links: list[str]) -> str:
    """Explain that linked save folders were not followed."""
    return (
        f"{len(skipped_links)} linked file(s) or folder(s) were not included because backups do not follow links: "
        f"{', '.join(skipped_links[:5])}{'...' if len(skipped_links) > 5 else ''}."
    )


def _saves_backup_dir(backup_root: str) -> str:
    cleaned = (backup_root or "").strip()
    if not cleaned:
        return ""
    safe_root = assert_safe_windows_target(cleaned)
    return assert_safe_windows_target(join_remote_target_path(safe_root, "Saves"))


def audit_emudeck(
    transport: HandheldTransport,
    preferred_data_root: str = "",
    *,
    custom_emulation_root: str | None = None,
    timeout: int = 30,
) -> dict[str, Any]:
    """Audit EmuDeck settings, ROM counts, ES-DE gamelist XMLs, save folders, and Syncthing conflicts (read-only)."""
    env = discover_environment(
        transport,
        preferred_data_root=preferred_data_root,
        custom_emulation_root=custom_emulation_root,
    )

    py = r"""
import json, os, xml.etree.ElementTree as ET

discovered_roots = %s
up = os.environ.get("USERPROFILE", "")
rad = os.environ.get("APPDATA", "")

skipped_paths = []

def _on_walk_err(err):
    p = str(getattr(err, "filename", "") or err)
    if p and p not in skipped_paths:
        skipped_paths.append(p)

def _safe_isdir(p):
    try:
        return bool(p and os.path.isdir(p))
    except OSError as exc:
        _on_walk_err(exc)
        return False

def _safe_isfile(p):
    try:
        return bool(p and os.path.isfile(p))
    except OSError as exc:
        _on_walk_err(exc)
        return False

def _safe_islink(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        st = os.lstat(p)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError as exc:
        _on_walk_err(exc)
        return False

def _safe_listdir(p):
    try:
        return sorted(os.listdir(p))
    except OSError as exc:
        _on_walk_err(exc)
        return []

settings_ps1_path = ""
settings_ps1_text = ""
for cand in (
    os.path.join(rad, "EmuDeck", "settings.ps1") if rad else "",
    os.path.join(up, "AppData", "Roaming", "EmuDeck", "settings.ps1") if up else "",
    os.path.join(up, "emudeck", "settings.ps1") if up else "",
):
    if cand and _safe_isfile(cand):
        settings_ps1_path = cand
        try:
            with open(cand, "r", encoding="utf-8-sig", errors="replace") as fh:
                settings_ps1_text = fh.read()
        except OSError:
            pass
        break

es_settings_path = ""
es_settings_text = ""
es_de_dirs = []
for cand in (
    os.path.join(up, "EmuDeck", "EmulationStation-DE", "ES-DE", "settings", "es_settings.xml") if up else "",
    os.path.join(rad, "EmuDeck", "EmulationStation-DE", "ES-DE", "settings", "es_settings.xml") if rad else "",
    os.path.join(rad, "EmuDeck", "EmulationStation-DE", "settings", "es_settings.xml") if rad else "",
    os.path.join(up, "ES-DE", "settings", "es_settings.xml") if up else "",
):
    if cand and _safe_isfile(cand):
        es_settings_path = cand
        es_de_dirs.append(os.path.dirname(os.path.dirname(cand)))
        try:
            with open(cand, "r", encoding="utf-8-sig", errors="replace") as fh:
                es_settings_text = fh.read()
        except OSError:
            pass
        break

ignored_rom_files = {
    "metadata.txt",
    "systeminfo.txt",
    "gamelist.xml",
    "desktop.ini",
    "thumbs.db",
    ".ds_store",
    ".gitkeep",
    "readme.txt",
    "readme.md",
}

rom_systems = {}
total_roms = 0
save_dirs = []
gamelist_files = []
syncthing_conflicts = []
seen_conflicts = set()

def _record_conflict(fp, system_hint):
    try:
        key = os.path.normcase(os.path.realpath(fp))
    except OSError:
        return
    if key in seen_conflicts:
        return
    seen_conflicts.add(key)
    try:
        sz = int(os.stat(fp).st_size)
    except OSError:
        sz = 0
    syncthing_conflicts.append({
        "path": fp,
        "filename": os.path.basename(fp),
        "system": system_hint,
        "size_bytes": sz,
    })

seen_roots = set()
seen_save_dirs = set()
for root in discovered_roots:
    if not root or _safe_islink(root) or not _safe_isdir(root):
        continue
    try:
        root_key = os.path.normcase(os.path.realpath(root))
    except OSError:
        continue
    if root_key in seen_roots:
        continue
    seen_roots.add(root_key)
    roms_root = os.path.join(root, "roms")
    if _safe_isdir(roms_root) and not _safe_islink(roms_root):
        systems = _safe_listdir(roms_root)
        for sys_name in systems:
            sys_dir = os.path.join(roms_root, sys_name)
            if not _safe_isdir(sys_dir) or _safe_islink(sys_dir):
                continue
            gl_cand = os.path.join(sys_dir, "gamelist.xml")
            if _safe_isfile(gl_cand):
                gamelist_files.append((sys_name, gl_cand))
            count = 0
            try:
                rom_walker = os.walk(sys_dir, onerror=_on_walk_err)
            except OSError as exc:
                _on_walk_err(exc)
                rom_walker = ()
            for r, dnames, fnames in rom_walker:
                dnames[:] = [
                    d for d in dnames
                    if d.lower() not in ("media", "downloaded_images", ".stfolder")
                    and not _safe_islink(os.path.join(r, d))
                ]
                for fn in fnames:
                    low = fn.lower()
                    full_p = os.path.join(r, fn)
                    if ".sync-conflict-" in low:
                        _record_conflict(full_p, sys_name)
                        continue
                    if low in ignored_rom_files or low.startswith("."):
                        continue
                    try:
                        if _safe_islink(full_p):
                            continue
                        _ = os.stat(full_p)
                    except OSError as exc:
                        _on_walk_err(exc)
                        continue
                    count += 1
            if count > 0:
                rom_systems[sys_name] = rom_systems.get(sys_name, 0) + count
                total_roms += count

    saves_root = os.path.join(root, "saves")
    if _safe_isdir(saves_root) and not _safe_islink(saves_root):
        try:
            save_key = os.path.normcase(os.path.realpath(saves_root))
        except OSError:
            save_key = ""
        if save_key and save_key not in seen_save_dirs:
            seen_save_dirs.add(save_key)
            save_dirs.append(saves_root)
        try:
            saves_walker = os.walk(saves_root, onerror=_on_walk_err)
        except OSError as exc:
            _on_walk_err(exc)
            saves_walker = ()
        for r, dnames, fnames in saves_walker:
            dnames[:] = [d for d in dnames if not _safe_islink(os.path.join(r, d))]
            for fn in fnames:
                if ".sync-conflict-" in fn.lower():
                    rel_parts = os.path.relpath(os.path.join(r, fn), saves_root).replace("\\", "/").split("/")
                    emu_hint = rel_parts[0] if rel_parts else "saves"
                    _record_conflict(os.path.join(r, fn), emu_hint)

for es_base in es_de_dirs:
    gl_root = os.path.join(es_base, "gamelists")
    if _safe_isdir(gl_root) and not _safe_islink(gl_root):
        for sys_name in _safe_listdir(gl_root):
            sys_dir = os.path.join(gl_root, sys_name)
            if _safe_islink(sys_dir):
                continue
            gl_file = os.path.join(sys_dir, "gamelist.xml")
            if _safe_isfile(gl_file) and not _safe_islink(gl_file):
                gamelist_files.append((sys_name, gl_file))

valid_gamelists = 0
invalid_gamelists = []
seen_gl = set()
for sys_name, gl_path in gamelist_files:
    try:
        gl_key = os.path.normcase(os.path.realpath(gl_path))
    except OSError:
        continue
    if gl_key in seen_gl:
        continue
    seen_gl.add(gl_key)
    try:
        import re as _re

        with open(gl_path, "r", encoding="utf-8-sig", errors="replace") as gfh:
            raw_gl = gfh.read()
        if "\x00" in raw_gl or not raw_gl.strip():
            raise ET.ParseError("Empty or binary gamelist.xml")
        body_gl = _re.sub(r"^\s*<\?xml[^?]*\?>\s*", "", raw_gl, count=1, flags=_re.I)
        wrapped_gl = ET.fromstring(f"<_esde_root>{body_gl}</_esde_root>")
        top_tags = {c.tag for c in list(wrapped_gl)}
        if not (top_tags & {"gameList", "alternativeEmulator"}):
            raise ET.ParseError("Missing <gameList> or <alternativeEmulator> element")
        valid_gamelists += 1
    except (OSError, ET.ParseError) as exc:
        invalid_gamelists.append({"system": sys_name, "path": gl_path, "error": str(exc)})

print(json.dumps({
    "settings_ps1_path": settings_ps1_path,
    "settings_ps1_text": settings_ps1_text,
    "es_settings_path": es_settings_path,
    "es_settings_text": es_settings_text,
    "rom_counts": rom_systems,
    "total_roms": total_roms,
    "save_dirs": save_dirs,
    "gamelists_checked": valid_gamelists + len(invalid_gamelists),
    "valid_gamelists": valid_gamelists,
    "invalid_gamelists": invalid_gamelists,
    "syncthing_conflicts": syncthing_conflicts,
    "skipped_paths": skipped_paths,
}))
""" % json.dumps(env.emulation_roots)  # noqa: UP031

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return {
            "ok": False,
            "emulation_roots": env.emulation_roots,
            "error": (res.stderr or "EmuDeck audit failed.").strip(),
        }

    raw = parse_remote_json_result(res, "EmuDeck audit failed.")
    ps1_roots = parse_emudeck_settings_ps1(str(raw.get("settings_ps1_text") or ""))
    es_roots = parse_es_de_settings_xml(str(raw.get("es_settings_text") or ""))

    warnings: list[str] = []
    conflicts = list(raw.get("syncthing_conflicts") or [])
    if conflicts:
        warnings.append(
            f"Detected {len(conflicts)} Syncthing save/ROM conflict file(s) (*.sync-conflict-*). "
            "Back up your EmuDeck saves before resolving or removing duplicate conflict copies."
        )
    invalid_gls = list(raw.get("invalid_gamelists") or [])
    if invalid_gls:
        warnings.append(
            f"Detected {len(invalid_gls)} malformed ES-DE gamelist.xml file(s). "
            "Re-saving metadata inside ES-DE or restoring from backup will repair them."
        )

    return {
        "ok": True,
        "emulation_roots": env.emulation_roots,
        "configured_ps1_roots": ps1_roots,
        "configured_es_de_roots": es_roots,
        "settings_ps1_path": str(raw.get("settings_ps1_path") or ""),
        "es_settings_path": str(raw.get("es_settings_path") or ""),
        "rom_counts": {str(k): json_int(v, "ROM count") for k, v in dict(raw.get("rom_counts") or {}).items()},
        "total_roms": json_int(raw.get("total_roms", 0), "total_roms"),
        "save_dirs": list(raw.get("save_dirs") or []),
        "gamelists_checked": json_int(raw.get("gamelists_checked", 0), "gamelists_checked"),
        "valid_gamelists": json_int(raw.get("valid_gamelists", 0), "valid_gamelists"),
        "invalid_gamelists": invalid_gls,
        "syncthing_conflicts": conflicts,
        "skipped_paths": list(raw.get("skipped_paths") or []),
        "warnings": warnings,
    }


def backup_emudeck_saves(
    transport: HandheldTransport,
    *,
    dry_run: bool = True,
    preferred_data_root: str = "",
    custom_emulation_root: str | None = None,
    timeout: int | None = None,
) -> dict[str, Any]:
    """Preview or zip <emulation_root>/saves into <backup_root>/Saves/EmuDeckSaves_<stamp>.zip."""
    env = discover_environment(
        transport,
        preferred_data_root=preferred_data_root,
        custom_emulation_root=custom_emulation_root,
    )
    if not env.backup_root:
        raise SafetyViolationError("Could not resolve a safe backup folder for EmuDeck saves.")
    saves_backup_dir = _saves_backup_dir(env.backup_root)

    py = (
        REMOTE_SAVE_COPY_SNIPPET
        + r"""
backup_dir = %s
dry_run = %s
try:
    info = backup_emudeck_zip(%s, backup_dir, dry_run) or {}
except (OSError, zipfile.BadZipFile) as exc:
    print(json.dumps({"ok": False, "backup_dir": backup_dir, "error": str(exc)}))
    raise SystemExit(0)
print(json.dumps({
    "ok": True,
    "dry_run": dry_run,
    "backup_dir": backup_dir,
    "archive_name": info.get("snapshot_id", ""),
    "zip_path": info.get("zip_path", ""),
    "sources": info.get("sources", []),
    "files": info.get("files", 0),
    "bytes": info.get("bytes", 0),
    "skipped_files": info.get("skipped_files", []),
    "skipped_links": info.get("skipped_links", []),
}))
""" % (json.dumps(saves_backup_dir), repr(bool(dry_run)), json.dumps(env.emulation_roots))  # noqa: UP031
    )

    res = transport.run_python(py, timeout=timeout if timeout is not None else SAVE_BACKUP_TIMEOUT_SECONDS)
    out = parse_remote_json_result(
        res, "EmuDeck save backup failed.",
        if_lost="The backup may still be running. Look in the list of backups in a few minutes.",
    )
    if not out.get("ok"):
        return out
    json_int(out.get("files"), "file count")
    json_int(out.get("bytes"), "backup size")
    out["warnings"] = [linked_items_warning(out["skipped_links"])] if out.get("skipped_links") else []
    if out.get("skipped_files"):
        out["partial"] = True
        out["warnings"].append(describe_incomplete_backup(out["skipped_files"], str(out.get("archive_name") or "")))
        if not dry_run:
            out["ok"] = False
            out["error"] = out["warnings"][-1]
    elif not dry_run and not out.get("archive_name"):
        out["ok"] = False
        out["nothing_to_back_up"] = True
        out["error"] = "No EmuDeck saves were found, so nothing was backed up."
    return out
