"""Strictly allowlisted PC <-> handheld file transfers with space checks and SHA-256 verification."""

from __future__ import annotations

import json
import posixpath
import re
from pathlib import Path, PureWindowsPath
from typing import Any

from ..discovery.paths import DiscoveredEnvironment, discover_environment
from ..safety import (
    REMOTE_WIN_LONG_PATH_PREAMBLE,
    SAFETY_SPACE_BUFFER_BYTES,
    SafetyViolationError,
    SpaceCheck,
    assert_safe_windows_target,
    json_int,
    parse_remote_json_result,
    sha256_file,
    validate_single_folder_name,
)
from ..safety import (
    is_posix_target_path as _is_posix_test_root,
)
from ..transport.base import DEFAULT_TRANSFER_CHUNK_SIZE, NO_HANDHELD_YET, HandheldTransport


def _join_root_subpath(base_path: str, *segments: str) -> str:
    if _is_posix_test_root(base_path):
        clean_base = base_path.rstrip("/") or "/"
        return posixpath.join(clean_base, *segments) if segments else clean_base
    clean_base = base_path.rstrip("\\/")
    if not segments:
        return clean_base
    return clean_base + "\\" + "\\".join(segments)


def _validate_target_within_root(target_path: str, root_path: str) -> str:
    if _is_posix_test_root(root_path):
        if not _is_posix_test_root(target_path):
            raise SafetyViolationError(f"Target path escaped allowed transfer root: {target_path}")
        return assert_safe_windows_target(target_path, allowed_roots=[root_path])
    if _is_posix_test_root(target_path):
        raise SafetyViolationError(f"Target path escaped allowed Windows transfer root: {target_path}")
    return assert_safe_windows_target(target_path, allowed_roots=[root_path])


def _parse_relative_segments(raw_rel: str, *, allow_empty: bool = True, label: str = "relative path") -> list[str]:
    cleaned = (raw_rel or "").strip()
    if not cleaned:
        if allow_empty:
            return []
        raise SafetyViolationError(f"{label} cannot be empty.")
    if cleaned.startswith(("/", "\\")) or ":" in cleaned or "\x00" in cleaned:
        raise SafetyViolationError(f"Absolute or drive-qualified {label} is not allowed: {raw_rel!r}")

    raw_tokens = re.split(r"[/\\]", cleaned)
    segments: list[str] = []
    for idx, tok in enumerate(raw_tokens):
        if tok == "" and idx == len(raw_tokens) - 1 and segments:
            continue
        segments.append(validate_single_folder_name(tok, label))
    if not segments and not allow_empty:
        raise SafetyViolationError(f"{label} must specify a file name.")
    return segments


def _resolve_user_profile(env: DiscoveredEnvironment) -> str:
    if env.user_profile.strip():
        return env.user_profile.strip().rstrip("\\/")
    if env.username.strip():
        safe_user = validate_single_folder_name(env.username.strip(), "Windows account folder")
        return f"C:\\Users\\{safe_user}"
    return ""


def _build_allowlisted_roots(env: DiscoveredEnvironment) -> dict[str, dict[str, Any]]:
    vol_map = {str(v.get("letter") or "").strip().upper(): v for v in env.volumes}
    roots: dict[str, dict[str, Any]] = {}

    def _register(root_id: str, label: str, raw_path: str, *, writable: bool) -> None:
        if not raw_path.strip():
            return
        validated_root = _validate_target_within_root(raw_path, raw_path)
        drive_letter = ""
        if re.match(r"^[A-Za-z]:", validated_root):
            drive_letter = validated_root[0].upper()
        vol = vol_map.get(drive_letter, {})
        vol_free = json_int(vol["free_bytes"], "free disk space") if vol.get("free_bytes") is not None else None
        vol_total = json_int(vol["total_bytes"], "disk size") if vol.get("total_bytes") is not None else None
        roots[root_id] = {
            "id": root_id,
            "label": label,
            "path": validated_root,
            "writable": writable,
            "drive": drive_letter,
            "free_bytes": vol_free,
            "total_bytes": vol_total,
        }

    if env.backup_root.strip():
        _register("inbox", "Companion Inbox", _join_root_subpath(env.backup_root, "Inbox"), writable=True)

    user_prof = _resolve_user_profile(env)
    if user_prof:
        _register("downloads", "Downloads", _join_root_subpath(user_prof, "Downloads"), writable=True)
        _register(
            "screenshots",
            "Screenshots",
            _join_root_subpath(user_prof, "Pictures", "Screenshots"),
            writable=True,
        )

    if env.emulation_roots:
        first_emu = env.emulation_roots[0].strip()
        if first_emu:
            _register(
                "emulation_roms",
                "Emulation ROMs",
                _join_root_subpath(first_emu, "roms"),
                writable=True,
            )

    if env.backup_root.strip():
        _register(
            "save_backups",
            "Save Backups (Read-Only)",
            _join_root_subpath(env.backup_root, "Saves"),
            writable=False,
        )

    return roots


def _get_validated_root(
    transport: HandheldTransport,
    root_id: str,
    preferred_data_root: str = "",
    *,
    custom_emulation_root: str | None = None,
    timeout: int = 25,
) -> tuple[DiscoveredEnvironment, dict[str, Any]]:
    clean_id = (root_id or "").strip()
    if not clean_id:
        raise SafetyViolationError("Transfer root_id cannot be empty.")
    env = discover_environment(
        transport,
        preferred_data_root=preferred_data_root,
        custom_emulation_root=custom_emulation_root,
        timeout=timeout,
    )
    roots = _build_allowlisted_roots(env)
    if clean_id == "emulation_bios" and "emulation_roms" in roots:
        # Not in the list of folders to browse: phones with an older app reject folder names they do not know.
        roms = roots["emulation_roms"]
        bios_path = _join_root_subpath(env.emulation_roots[0].strip(), "bios")
        roots[clean_id] = {
            **roms,
            "id": clean_id,
            "label": "Emulation System Files",
            "path": _validate_target_within_root(bios_path, bios_path),
        }
    if clean_id not in roots:
        raise SafetyViolationError(
            "That folder was not found on the handheld."
            if roots
            else NO_HANDHELD_YET
            if getattr(transport, "host", None) == ""
            else "The handheld's folders could not be read. Check that it is awake and connected, then try again."
        )
    return env, roots[clean_id]


def list_transfer_roots(
    transport: HandheldTransport,
    preferred_data_root: str = "",
    *,
    custom_emulation_root: str | None = None,
    timeout: int = 25,
) -> dict:
    """Return strictly allowlisted file transfer roots resolved from discovered handheld paths."""
    env = discover_environment(
        transport,
        preferred_data_root=preferred_data_root,
        custom_emulation_root=custom_emulation_root,
        timeout=timeout,
    )
    roots_map = _build_allowlisted_roots(env)
    roots_list = list(roots_map.values())
    return {
        "ok": True,
        "backup_root": env.backup_root,
        "roots": roots_list,
    }


def list_remote_directory(
    transport: HandheldTransport,
    *,
    root_id: str,
    rel_path: str = "",
    preferred_data_root: str = "",
    custom_emulation_root: str | None = None,
    timeout: int = 25,
) -> dict:
    """Browse files and folders inside an allowlisted handheld transfer root."""
    _, root = _get_validated_root(
        transport,
        root_id,
        preferred_data_root=preferred_data_root,
        custom_emulation_root=custom_emulation_root,
        timeout=timeout,
    )
    segments = _parse_relative_segments(rel_path, allow_empty=True, label="directory segment")
    target_dir = _validate_target_within_root(
        _join_root_subpath(root["path"], *segments),
        root["path"],
    )

    py = (
        "import datetime, json, os, sys\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + r"""
root_path = %s
target_dir = %s

def _is_reparse_or_link(p):
    try:
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

if not os.path.exists(target_dir):
    print(json.dumps({"ok": True, "exists": False, "entries": []}))
    sys.exit(0)

if _is_reparse_or_link(target_dir) or not os.path.isdir(target_dir):
    print(json.dumps({"ok": False, "error": "Target path is not a regular directory."}))
    sys.exit(0)

real_root = os.path.normcase(os.path.realpath(root_path)) if os.path.exists(root_path) else os.path.normcase(os.path.abspath(root_path))
real_target = os.path.normcase(os.path.realpath(target_dir))
if os.path.commonpath([real_root, real_target]) != real_root:
    print(json.dumps({"ok": False, "error": "Directory resolved outside allowlisted transfer root."}))
    sys.exit(0)

entries = []
try:
    with os.scandir(target_dir) as it:
        for entry in it:
            if entry.is_symlink() or _is_reparse_or_link(entry.path):
                continue
            try:
                is_d = entry.is_dir(follow_symlinks=False)
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            mtime_iso = fmt_epoch_local(st.st_mtime)
            entries.append({
                "name": entry.name,
                "is_dir": is_d,
                "size_bytes": 0 if is_d else int(st.st_size),
                "modified_at": mtime_iso,
            })
except OSError as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
    sys.exit(0)

entries.sort(key=lambda item: (not item["is_dir"], item["name"].lower()))
print(json.dumps({"ok": True, "exists": True, "entries": entries}))
""" % (json.dumps(root["path"]), json.dumps(target_dir))  # noqa: UP031
    )

    res = transport.run_python(py, timeout=timeout)
    parsed = parse_remote_json_result(res, "Could not list remote transfer directory.", require_ok=True)

    clean_rel = "/".join(segments)
    enriched = []
    for item in parsed.get("entries", []):
        json_int(item.get("size_bytes"), "file size")
        name = str(item.get("name") or "")
        item_rel = f"{clean_rel}/{name}" if clean_rel else name
        enriched.append({**item, "rel_path": item_rel})

    return {
        "ok": True,
        "root_id": root["id"],
        "writable": bool(root["writable"]),
        "root_path": root["path"],
        "path": target_dir,
        "rel_path": clean_rel,
        "exists": bool(parsed.get("exists", False)),
        "entries": enriched,
    }


def send_file_to_handheld(
    transport: HandheldTransport,
    *,
    local_path: str | Path,
    root_id: str,
    rel_dir: str = "",
    overwrite: bool = False,
    preferred_data_root: str = "",
    custom_emulation_root: str | None = None,
    progress: Any | None = None,
    chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
    safety_buffer_bytes: int = SAFETY_SPACE_BUFFER_BYTES,
    timeout: int = 30,
) -> dict:
    """Upload a local file to a writable allowlisted handheld root with 2 GiB headroom and SHA-256 verification."""
    src_p = Path(local_path)
    if ".." in src_p.parts:
        raise SafetyViolationError(f"Path traversal ('..') is blocked in local_path: {local_path}")
    if not src_p.is_file() or src_p.is_symlink():
        raise SafetyViolationError(f"Local source must be an existing regular file: {local_path}")

    safe_filename = validate_single_folder_name(src_p.name, "upload filename")
    file_size = int(src_p.stat().st_size)

    _, root = _get_validated_root(
        transport,
        root_id,
        preferred_data_root=preferred_data_root,
        custom_emulation_root=custom_emulation_root,
        timeout=timeout,
    )
    if not root["writable"]:
        raise SafetyViolationError(
            f"Transfer root '{root_id}' is read-only; uploads and raw overwrites are blocked."
        )

    dir_segments = _parse_relative_segments(rel_dir, allow_empty=True, label="destination subfolder")
    remote_dest = _validate_target_within_root(
        _join_root_subpath(root["path"], *dir_segments, safe_filename),
        root["path"],
    )

    if root["free_bytes"] is not None:
        vol_space = SpaceCheck(
            required_bytes=file_size,
            buffer_bytes=max(0, int(safety_buffer_bytes)),
            available_bytes=max(0, int(root["free_bytes"])),
        )
        if not vol_space.ok:
            need_gib = (vol_space.required_bytes + vol_space.buffer_bytes) / (1024**3)
            avail_gib = vol_space.available_bytes / (1024**3)
            raise SafetyViolationError(
                f"Not enough free space on the handheld: this needs {need_gib:.2f} GiB (some of that is kept spare), and {avail_gib:.2f} GiB is free."
            )

    precheck_py = (
        "import json, os, shutil, sys\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + r"""
root_path = %s
remote_dest = %s

def _is_reparse_or_link(p):
    try:
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

cur = root_path
while cur and not os.path.exists(cur):
    parent = os.path.dirname(cur)
    if parent == cur:
        break
    cur = parent

if cur and os.path.exists(cur):
    real_base = os.path.normcase(os.path.realpath(cur))
    check_p = os.path.dirname(remote_dest)
    while check_p and len(check_p) >= len(cur):
        if _is_reparse_or_link(check_p):
            print(json.dumps({"ok": False, "error": "That folder is a link to another place, so the file was not sent."}))
            sys.exit(0)
        if os.path.exists(check_p):
            rp = os.path.normcase(os.path.realpath(check_p))
            if os.path.commonpath([real_base, rp]) != real_base:
                print(json.dumps({"ok": False, "error": "Destination escaped transfer root."}))
                sys.exit(0)
        nxt = os.path.dirname(check_p)
        if nxt == check_p:
            break
        check_p = nxt

exists = os.path.lexists(remote_dest)
is_dir = os.path.isdir(remote_dest)
is_link = _is_reparse_or_link(remote_dest)
disk_free = None
if cur and os.path.exists(cur):
    try:
        disk_free = int(shutil.disk_usage(cur).free)
    except OSError:
        disk_free = None

print(json.dumps({
    "ok": True,
    "exists": exists,
    "is_dir": is_dir,
    "is_link": is_link,
    "disk_free": disk_free,
}))
""" % (json.dumps(root["path"]), json.dumps(remote_dest))  # noqa: UP031
    )

    pre_res = transport.run_python(precheck_py, timeout=timeout)
    existed_before = False
    if pre_res.ok and pre_res.stdout.strip():
        pre_data = json.loads(pre_res.stdout)
        if not pre_data.get("ok"):
            raise SafetyViolationError(str(pre_data.get("error") or "Destination precheck failed."))
        if pre_data.get("is_dir") or pre_data.get("is_link"):
            raise SafetyViolationError(
                f"There is already a folder named '{safe_filename}' in that place. Rename your file, then send it again."
            )
        existed_before = bool(pre_data.get("exists"))
        if existed_before and not overwrite:
            raise SafetyViolationError(
                f"'{safe_filename}' already exists in that folder on the handheld. Choose to replace it, or rename your file."
            )
        if root["free_bytes"] is None and pre_data.get("disk_free") is not None:
            disk_space = SpaceCheck(
                required_bytes=file_size,
                buffer_bytes=max(0, int(safety_buffer_bytes)),
                available_bytes=json_int(pre_data["disk_free"], "free disk space"),
            )
            if not disk_space.ok:
                need_gib = (disk_space.required_bytes + disk_space.buffer_bytes) / (1024**3)
                avail_gib = disk_space.available_bytes / (1024**3)
                raise SafetyViolationError(
                    f"Not enough free space on the handheld: this needs {need_gib:.2f} GiB (some of that is kept spare), and {avail_gib:.2f} GiB is free."
                )
    elif _is_posix_test_root(remote_dest):
        rem_p = Path(remote_dest)
        if rem_p.is_symlink() or rem_p.is_dir():
            raise SafetyViolationError(
                f"There is already a folder named '{safe_filename}' in that place. Rename your file, then send it again."
            )
        existed_before = rem_p.exists()
        if existed_before and not overwrite:
            raise SafetyViolationError(
                f"'{safe_filename}' already exists in that folder on the handheld. Choose to replace it, or rename your file."
            )
    else:
        raise SafetyViolationError((pre_res.stderr or "Could not verify remote upload destination.").strip())

    expected_sha = sha256_file(src_p).lower()
    up_out = transport.upload_file(
        src_p,
        remote_dest,
        chunk_size=chunk_size,
        progress_cb=progress,
    )
    reported_sha = str(up_out.get("sha256") or "").lower()
    reported_bytes = int(up_out.get("bytes", -1))
    if not up_out.get("ok") or reported_sha != expected_sha or reported_bytes != file_size:
        raise SafetyViolationError(f"{safe_filename} did not arrive complete. Send it again.")

    return {
        "ok": True,
        "root_id": root["id"],
        "remote_path": remote_dest,
        "local_path": str(src_p),
        "bytes": file_size,
        "sha256": expected_sha,
        "overwrote": existed_before,
    }


def pull_file_from_handheld(
    transport: HandheldTransport,
    *,
    root_id: str,
    rel_path: str,
    local_dest: str | Path,
    preferred_data_root: str = "",
    custom_emulation_root: str | None = None,
    progress: Any | None = None,
    overwrite: bool = False,
    chunk_size: int = DEFAULT_TRANSFER_CHUNK_SIZE,
    timeout: int = 30,
) -> dict:
    """Download a file from an allowlisted handheld root (including read-only save_backups) with SHA-256 verification."""
    _, root = _get_validated_root(
        transport,
        root_id,
        preferred_data_root=preferred_data_root,
        custom_emulation_root=custom_emulation_root,
        timeout=timeout,
    )
    segments = _parse_relative_segments(rel_path, allow_empty=False, label="remote file path")
    remote_src = _validate_target_within_root(
        _join_root_subpath(root["path"], *segments),
        root["path"],
    )

    dst_raw = Path(local_dest)
    if ".." in dst_raw.parts or ".." in PureWindowsPath(str(local_dest)).parts:
        raise SafetyViolationError(f"Path traversal ('..') is blocked in local_dest: {local_dest}")

    leaf_name = segments[-1]
    dst_file = (dst_raw / leaf_name) if dst_raw.is_dir() else dst_raw
    if dst_file.is_symlink() or dst_file.is_dir():
        raise SafetyViolationError(f"{dst_file} is a folder or a link, so the file can't be saved there. Choose another name.")
    if dst_file.exists() and not overwrite:
        raise SafetyViolationError(f"{dst_file} already exists on this computer. Choose to replace it, or save the file somewhere else.")

    check_remote_py = (
        "import json, os, sys\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + r"""
root_path = %s
remote_src = %s

def _is_reparse_or_link(p):
    try:
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

if not os.path.exists(remote_src):
    print(json.dumps({"ok": False, "not_found": True, "error": f"This file is no longer on the handheld: {remote_src}"}))
    sys.exit(0)
if _is_reparse_or_link(remote_src) or not os.path.isfile(remote_src):
    print(json.dumps({"ok": False, "error": "Only files can be downloaded, not folders or links."}))
    sys.exit(0)
cur_p = os.path.dirname(remote_src)
while cur_p and len(cur_p) >= len(root_path):
    if _is_reparse_or_link(cur_p):
        print(json.dumps({"ok": False, "error": "That folder is a link to another place, so the file was not downloaded."}))
        sys.exit(0)
    nxt_p = os.path.dirname(cur_p)
    if nxt_p == cur_p:
        break
    cur_p = nxt_p
real_root = os.path.normcase(os.path.realpath(root_path))
real_src = os.path.normcase(os.path.realpath(remote_src))
if os.path.commonpath([real_root, real_src]) != real_root:
    print(json.dumps({"ok": False, "error": "Remote file escaped allowlisted transfer root."}))
    sys.exit(0)
print(json.dumps({"ok": True}))
""" % (json.dumps(root["path"]), json.dumps(remote_src))  # noqa: UP031
    )

    chk = transport.run_python(check_remote_py, timeout=timeout)
    if chk.ok and chk.stdout.strip():
        cdata = json.loads(chk.stdout)
        if not cdata.get("ok"):
            if cdata.get("not_found"):
                raise FileNotFoundError(str(cdata.get("error") or f"This file is no longer on the handheld: {remote_src}"))
            raise SafetyViolationError(str(cdata.get("error") or "Remote source check failed."))
    elif _is_posix_test_root(remote_src):
        rem_p = Path(remote_src)
        if not rem_p.exists():
            raise FileNotFoundError(f"This file is no longer on the handheld: {remote_src}")
        if rem_p.is_symlink() or not rem_p.is_file():
            raise SafetyViolationError("Only files can be downloaded, not folders or links.")
    else:
        raise SafetyViolationError((chk.stderr or "Could not verify remote download source.").strip())

    preexisting = dst_file.exists()
    dl_out = transport.download_file(
        remote_src,
        dst_file,
        chunk_size=chunk_size,
        progress_cb=progress,
    )
    reported_sha = str(dl_out.get("sha256") or "").lower()
    if not dl_out.get("ok") or not dst_file.is_file():
        if not preexisting and dst_file.is_file() and not dst_file.is_symlink():
            dst_file.unlink(missing_ok=True)
        raise SafetyViolationError(
            str(dl_out.get("error") or f"Download failed for {leaf_name}.")
        )
    local_sha = sha256_file(dst_file).lower()
    if not reported_sha or local_sha != reported_sha:
        if not preexisting and not dst_file.is_symlink():
            dst_file.unlink(missing_ok=True)
        raise SafetyViolationError(f"{leaf_name} did not arrive complete. Download it again.")

    return {
        "ok": True,
        "root_id": root["id"],
        "remote_path": remote_src,
        "local_path": str(dst_file),
        "bytes": int(dst_file.stat().st_size),
        "sha256": local_sha,
    }
