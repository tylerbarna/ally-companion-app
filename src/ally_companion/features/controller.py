"""User-data-only controller profile inspection, backup, and restore (zero driver or OEM binary access)."""

from __future__ import annotations

import json
from typing import Any

from ..discovery.paths import discover_environment
from ..safety import (
    SafetyViolationError,
    assert_safe_windows_target,
    lost_connection,
    parse_remote_json_result,
    validate_single_folder_name,
)
from ..safety import (
    join_remote_target_path as _join_target,
)
from ..transport.base import HandheldTransport

OEM_AND_STEAM_UI_PROCESSES = frozenset({
    "steam",
    "steamwebhelper",
    "armourycrate",
    "armourycratese",
    "armourycrate.userinterface",
    "legionspace",
    "msicenterm",
})

FORBIDDEN_DRIVER_EXTENSIONS = frozenset({".sys", ".inf", ".cat", ".pnf", ".drv"})


def _validate_user_profile_target(raw_path: str) -> str:
    cleaned = (raw_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise SafetyViolationError("Controller profile path cannot be empty.")
    low_norm = cleaned.replace("/", "\\").lower()
    if (
        "\\drivers\\" in low_norm
        or "\\system32\\" in low_norm
        or "\\appdata\\local\\asus" in low_norm
        or low_norm.endswith(("\\drivers", "\\system32"))
    ):
        raise SafetyViolationError(f"Refusing access to driver or OEM system directory: {raw_path}")
    for ext in FORBIDDEN_DRIVER_EXTENSIONS:
        if low_norm.endswith(ext):
            raise SafetyViolationError(f"Driver files ({ext}) are strictly off-limits: {raw_path}")
    return assert_safe_windows_target(cleaned)


def _controller_backups_dir(backup_root: str) -> str:
    return _validate_user_profile_target(_join_target(backup_root, "ControllerProfiles"))


def _query_blocking_ui_processes(transport: HandheldTransport, *, timeout: int = 10) -> list[str]:
    ps_procs = "(Get-Process -ErrorAction SilentlyContinue | Select-Object -ExpandProperty ProcessName) -join ','"
    res = transport.run_powershell(ps_procs, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        raise SafetyViolationError(
            "Could not check whether Steam or handheld control apps are running, so controller profiles "
            "were not changed. Check the connection and try again."
        )
    running = {p.strip().lower().removesuffix(".exe") for p in res.stdout.split(",") if p.strip()}
    return sorted(running & OEM_AND_STEAM_UI_PROCESSES)


_DISCOVER_CONTROLLER_SOURCES_SNIPPET = r"""
def _discover_controller_data(steam_path_hint, extra_dirs):
    up = os.environ.get("USERPROFILE", "")
    lad = os.environ.get("LOCALAPPDATA", "")
    rad = os.environ.get("APPDATA", "")
    pf = os.environ.get("ProgramFiles", r"C:\Program Files")
    pfx = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")

    def _is_link_or_junction(p):
        try:
            if not p:
                return False
            if os.path.islink(p):
                return True
            st = os.lstat(p)
            return bool(getattr(st, "st_file_attributes", 0) & 0x400)
        except OSError:
            return False

    acse_installed = False
    acse_uwp_profile_dirs = []
    if lad and os.path.isdir(os.path.join(lad, "Packages")):
        try:
            for pkg in sorted(os.listdir(os.path.join(lad, "Packages"))):
                pkg_low = pkg.lower()
                if pkg_low.startswith("b9eced6f.armourycratese_") or "armourycratese" in pkg_low:
                    acse_installed = True
                    local_state = os.path.join(lad, "Packages", pkg, "LocalState")
                    acse_uwp_profile_dirs.append((
                        "Armoury Crate SE Game Profiles",
                        os.path.join(local_state, "ConsoleGameProfile"),
                    ))
                    acse_uwp_profile_dirs.append((
                        "Armoury Crate SE Gamepad Profiles",
                        os.path.join(local_state, "GamePadCustomize"),
                    ))
        except OSError:
            pass
    if not acse_installed:
        for cand in (
            os.path.join(pf, r"ASUS\Armoury Crate SE"),
            os.path.join(pfx, r"ASUS\Armoury Crate SE"),
        ):
            if os.path.isdir(cand):
                acse_installed = True
                break

    legion_installed = any(
        os.path.exists(p)
        for p in (
            os.path.join(pf, r"Lenovo\LegionSpace\LegionSpace.exe"),
            os.path.join(lad, r"Programs\Lenovo\LegionSpace\LegionSpace.exe"),
        )
    )
    msi_installed = any(
        os.path.isdir(p)
        for p in (
            os.path.join(pf, r"MSI\MSI Center M"),
            os.path.join(pfx, r"MSI\MSI Center M"),
        )
    )

    forbidden_exts = {".sys", ".inf", ".cat", ".pnf", ".drv"}
    blocked_tokens = (
        "\\windows\\",
        "\\system32\\",
        "\\drivers\\",
        "\\programdata\\",
        "\\program files\\asus",
        "\\program files (x86)\\asus",
        "\\appdata\\local\\asus",
    )

    def _is_safe_user_dir(d):
        if not d or not os.path.isdir(d) or _is_link_or_junction(d):
            return False
        nlow = os.path.abspath(d).replace("/", "\\").lower() + "\\"
        return not any(tok in nlow for tok in blocked_tokens)

    sources = []
    seen = set()

    def _add_source(label, folder):
        if not _is_safe_user_dir(folder):
            return
        key = os.path.normcase(os.path.abspath(folder))
        if key in seen:
            return
        files = []
        tot_b = 0
        for r, dnames, fs in os.walk(folder):
            if _is_link_or_junction(r):
                dnames[:] = []
                continue
            dnames[:] = [dn for dn in dnames if not _is_link_or_junction(os.path.join(r, dn))]
            for fn in sorted(fs):
                if os.path.splitext(fn)[1].lower() in forbidden_exts:
                    continue
                fp = os.path.join(r, fn)
                if _is_link_or_junction(fp):
                    continue
                try:
                    sz = int(os.path.getsize(fp))
                except OSError:
                    continue
                rel = os.path.relpath(fp, folder).replace("\\", "/")
                files.append((fp, rel, sz))
                tot_b += sz
        if files:
            seen.add(key)
            sources.append({
                "label": label,
                "path": folder,
                "file_count": len(files),
                "total_bytes": tot_b,
                "_files": files,
            })

    if steam_path_hint and os.path.isdir(os.path.join(steam_path_hint, "userdata")):
        ud_root = os.path.join(steam_path_hint, "userdata")
        try:
            for uid in sorted(os.listdir(ud_root)):
                cc_dir = os.path.join(ud_root, uid, "config", "controller_configs")
                _add_source(f"Steam Controller Configs ({uid})", cc_dir)
        except OSError:
            pass

    for acse_lbl, acse_dir in acse_uwp_profile_dirs:
        _add_source(acse_lbl, acse_dir)

    if up:
        docs = os.path.join(up, "Documents")
        for lbl, rel_sub in (
            ("Armoury Crate Exported Profiles", "ArmouryCrateProfiles"),
            ("User Controller Profiles", "ControllerProfiles"),
            ("Legion Space Exported Profiles", os.path.join("LegionSpace", "Profiles")),
            ("MSI Center M Exported Profiles", os.path.join("MSI Center M", "Profiles")),
        ):
            _add_source(lbl, os.path.join(docs, rel_sub))

    if rad:
        _add_source("Legion Space Roaming Profiles", os.path.join(rad, "LegionSpace", "Profiles"))

    for idx, extra in enumerate(extra_dirs or []):
        _add_source(f"Controller Profile Folder {idx + 1}", extra)

    return {
        "oem_suites": {
            "armoury_crate_se": acse_installed,
            "legion_space": legion_installed,
            "msi_center_m": msi_installed,
        },
        "sources": sources,
    }
"""


def inspect_controller_profiles(
    transport: HandheldTransport,
    *,
    preferred_data_root: str = "",
    extra_profile_dirs: list[str] | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    """Inspect installed OEM control suites and user-data controller config folders in read-only mode."""
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    validated_extras = [_validate_user_profile_target(d) for d in (extra_profile_dirs or []) if str(d).strip()]

    py = (
        "import json, os\n"
        + _DISCOVER_CONTROLLER_SOURCES_SNIPPET
        + """
info = _discover_controller_data(%s, %s)
clean_sources = [{k: v for k, v in s.items() if k != "_files"} for s in info["sources"]]
print(json.dumps({
    "ok": True,
    "oem_suites": info["oem_suites"],
    "sources": clean_sources,
    "total_files": sum(s["file_count"] for s in clean_sources),
    "total_bytes": sum(s["total_bytes"] for s in clean_sources),
}))
""" % (  # noqa: UP031
            json.dumps(env.steam_path),
            json.dumps(validated_extras),
        )
    )

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return {
            "ok": False,
            "oem_suites": {"armoury_crate_se": False, "legion_space": False, "msi_center_m": False},
            "sources": [],
            "total_files": 0,
            "total_bytes": 0,
            "error": (res.stderr or "Could not inspect controller profiles.").strip(),
        }
    return json.loads(res.stdout)


def backup_controller_profiles(
    transport: HandheldTransport,
    *,
    dry_run: bool = True,
    preferred_data_root: str = "",
    extra_profile_dirs: list[str] | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    """Preview or archive user-data controller profiles into <backup_root>/ControllerProfiles/Profiles_<stamp>.zip."""
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        raise SafetyViolationError("Could not resolve a safe backup folder for controller profiles.")
    backups_dir = _controller_backups_dir(env.backup_root)
    validated_extras = [_validate_user_profile_target(d) for d in (extra_profile_dirs or []) if str(d).strip()]

    py = (
        "import datetime, hashlib, json, os, re, zipfile\n"
        + _DISCOVER_CONTROLLER_SOURCES_SNIPPET
        + r"""
backups_dir = %s
dry_run = %s
info = _discover_controller_data(%s, %s)
sources = info["sources"]
clean_sources = [{k: v for k, v in s.items() if k != "_files"} for s in sources]
tot_files = sum(s["file_count"] for s in clean_sources)
tot_bytes = sum(s["total_bytes"] for s in clean_sources)

def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            b = fh.read(65536)
            if not b:
                break
            h.update(b)
    return h.hexdigest()

if dry_run or not sources:
    print(json.dumps({
        "ok": True,
        "dry_run": dry_run,
        "backup_dir": backups_dir,
        "archive_name": "",
        "archive_path": "",
        "oem_suites": info["oem_suites"],
        "sources": clean_sources,
        "total_files": tot_files,
        "total_bytes": tot_bytes,
    }))
    raise SystemExit(0)

os.makedirs(backups_dir, exist_ok=True)
stamp = datetime.datetime.now().astimezone().strftime("%%Y%%m%%d_%%H%%M%%S")
arc_name = f"Profiles_{stamp}.zip"
idx = 1
while os.path.exists(os.path.join(backups_dir, arc_name)):
    arc_name = f"Profiles_{stamp}_{idx}.zip"
    idx += 1
arc_path = os.path.join(backups_dir, arc_name)

manifest_sources = []
part_path = arc_path + ".part"  # so that a backup that was cut off never looks like a finished one
with zipfile.ZipFile(part_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
    for s_idx, src in enumerate(sources):
        safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", src["label"]).strip("_") or f"source_{s_idx}"
        folder_key = f"{s_idx}_{safe_slug}"
        file_entries = []
        for full_p, rel_p, sz in src["_files"]:
            arc_member = f"{folder_key}/{rel_p}"
            digest = _sha256(full_p)
            zf.write(full_p, arcname=arc_member)
            file_entries.append({
                "arcname": arc_member,
                "rel_path": rel_p,
                "original_path": full_p,
                "bytes": sz,
                "sha256": digest,
            })
        manifest_sources.append({
            "folder_key": folder_key,
            "label": src["label"],
            "source_path": src["path"],
            "file_count": len(file_entries),
            "total_bytes": src["total_bytes"],
            "files": file_entries,
        })
    manifest = {
        "archive_name": arc_name,
        "kind": "controller_profiles",
        "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "oem_suites": info["oem_suites"],
        "total_files": tot_files,
        "total_bytes": tot_bytes,
        "sources": manifest_sources,
    }
    zf.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
os.replace(part_path, arc_path)

print(json.dumps({
    "ok": True,
    "dry_run": False,
    "backup_dir": backups_dir,
    "archive_name": arc_name,
    "archive_path": arc_path,
    "oem_suites": info["oem_suites"],
    "sources": clean_sources,
    "total_files": tot_files,
    "total_bytes": tot_bytes,
}))
""" % (  # noqa: UP031
            json.dumps(backups_dir),
            repr(bool(dry_run)),
            json.dumps(env.steam_path),
            json.dumps(validated_extras),
        )
    )

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        lost = lost_connection(res, "The backup may be there already. Look in the list before you make another.")
        raise SafetyViolationError(lost or (res.stderr or "Controller profile backup failed.").strip())
    return json.loads(res.stdout)


def list_controller_profile_backups(
    transport: HandheldTransport,
    *,
    preferred_data_root: str = "",
    timeout: int = 20,
) -> dict[str, Any]:
    """List saved controller profile zip archives in <backup_root>/ControllerProfiles."""
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        return {"ok": False, "backup_dir": "", "archives": []}
    backups_dir = _controller_backups_dir(env.backup_root)

    py = r"""
import json, os, zipfile

backups_dir = %s
if not os.path.isdir(backups_dir):
    print(json.dumps({"ok": True, "backup_dir": backups_dir, "archives": []}))
    raise SystemExit(0)

archives = []
for fn in sorted(os.listdir(backups_dir), reverse=True):
    if not fn.lower().endswith(".zip"):
        continue
    fp = os.path.join(backups_dir, fn)
    if not os.path.isfile(fp) or os.path.islink(fp):
        continue
    try:
        with zipfile.ZipFile(fp, "r") as zf:
            if "manifest.json" not in zf.namelist():
                continue
            meta = json.loads(zf.read("manifest.json").decode("utf-8"))
        archives.append({
            "archive_name": fn,
            "kind": str(meta.get("kind") or "controller_profiles"),
            "created_at": str(meta.get("created_at") or ""),
            "total_files": int(meta.get("total_files") or 0),
            "total_bytes": int(meta.get("total_bytes") or 0),
            "sources": [str(s.get("label") or "") for s in (meta.get("sources") or []) if isinstance(s, dict)],
        })
    except (OSError, zipfile.BadZipFile, ValueError):
        continue

print(json.dumps({"ok": True, "backup_dir": backups_dir, "archives": archives}))
""" % json.dumps(backups_dir)  # noqa: UP031

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return {"ok": False, "backup_dir": backups_dir, "archives": []}
    return json.loads(res.stdout)


def restore_controller_profiles(
    transport: HandheldTransport,
    *,
    archive_name: str,
    dry_run: bool = True,
    preferred_data_root: str = "",
    target_overrides: dict[str, str] | None = None,
    timeout: int = 60,
    proc_timeout: int = 10,
) -> dict[str, Any]:
    """Restore user controller profile configs after verifying OEM UI/Steam closed and saving pre_restore_<stamp>.zip."""
    safe_archive = validate_single_folder_name(archive_name, "controller profile archive")
    if not safe_archive.lower().endswith(".zip"):
        raise SafetyViolationError("Controller profile backup archive must be a .zip file.")

    blocking = _query_blocking_ui_processes(transport, timeout=proc_timeout)
    if blocking:
        raise SafetyViolationError(
            f"Close Steam and handheld control apps before restoring controller profiles ({', '.join(blocking)})."
        )

    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.backup_root:
        raise SafetyViolationError("Could not resolve a safe backup folder for controller profile restore.")
    backups_dir = _controller_backups_dir(env.backup_root)

    clean_overrides: dict[str, str] = {}
    for k, v in (target_overrides or {}).items():
        if str(v or "").strip():
            clean_overrides[str(k)] = _validate_user_profile_target(str(v))

    py = r"""
import datetime, hashlib, json, os, posixpath, re, sys, zipfile

backups_dir = %s
archive_name = %s
dry_run = %s
overrides = %s

forbidden_exts = {".sys", ".inf", ".cat", ".pnf", ".drv"}
blocked_win_prefixes = (
    "c:\\windows", "c:\\programdata", "c:\\recovery", "c:\\boot", "c:\\efi",
    "c:\\system volume information", "c:\\$recycle.bin",
    "c:\\program files\\windowsapps", "c:\\program files\\asus", "c:\\program files (x86)\\asus",
)
blocked_subpaths = ("\\appdata\\local\\asus", "\\appdata\\local\\microsoft\\windows", "\\ntuser.dat", "\\drivers\\")

def _is_link_or_junction(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        return bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

blocked_posix_prefixes = (
    "/windows", "/programdata", "/recovery", "/boot", "/efi",
    "/system volume information", "/$recycle.bin",
    "/program files/windowsapps", "/program files/asus", "/program files (x86)/asus",
    "/etc", "/usr", "/bin", "/sbin", "/system", "/library",
    "/mnt/c/windows", "/mnt/c/programdata", "/mnt/c/recovery", "/mnt/c/boot", "/mnt/c/efi",
    "/mnt/c/system volume information", "/mnt/c/$recycle.bin",
    "/mnt/c/program files/windowsapps", "/mnt/c/program files/asus", "/mnt/c/program files (x86)/asus",
)
shortname_re = re.compile(r"^(?:progra|window|winnt|recove|system|users|docume|appdat|\$recyc)[a-z0-9_$-]*~\d+$", re.I)
reserved_stems = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}

def _validate_dest(raw_p):
    cleaned = (raw_p or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise ValueError("Invalid restore destination.")
    if cleaned.startswith(("\\\\", "//", "\\")):
        raise ValueError("UNC or drive-less backslash paths are blocked.")
    if os.path.splitext(cleaned)[1].lower() in forbidden_exts:
        raise ValueError(f"Driver files are blocked from controller profile restore: {raw_p}")
    segs = [s for s in cleaned.replace("\\", "/").split("/") if s]
    if ".." in segs:
        raise ValueError(f"Path traversal blocked: {raw_p}")
    for s in segs:
        if len(s) == 2 and s[1] == ":" and s[0].isalpha():
            continue
        if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in s):
            raise ValueError(f"Unsafe or NTFS stream character in restore destination: {raw_p}")
        if s.endswith((".", " ")) or shortname_re.match(s) or shortname_re.match(s.rstrip(". ")):
            raise ValueError(f"Protected or trailing-dot/space segment blocked: {raw_p}")
        if s.split(".", 1)[0].strip().upper() in reserved_stems:
            raise ValueError(f"Reserved Windows device name blocked: {raw_p}")
    low_slash = cleaned.replace("/", "\\").lower()
    for sub in blocked_subpaths:
        if sub in low_slash or low_slash.endswith(sub.rstrip("\\")):
            raise ValueError(f"Protected or OEM system path blocked: {raw_p}")
    if cleaned.startswith("/"):
        if os.name == "nt":
            raise ValueError(f"Drive-less forward-slash path blocked on Windows: {raw_p}")
        if "\\" in cleaned or cleaned.rstrip("/") == "":
            raise ValueError(f"Invalid POSIX restore destination: {raw_p}")
        pclean = posixpath.normpath(cleaned).rstrip("/")
        plow = "/" + "/".join(seg.rstrip(". ").lower() for seg in pclean.split("/") if seg)
        if pclean in ("", ".") or plow in ("/", "/users", "/mnt/c", "/mnt/c/users"):
            raise ValueError(f"Protected root blocked: {raw_p}")
        for pref in blocked_posix_prefixes:
            if plow == pref or plow.startswith(pref + "/"):
                raise ValueError(f"Protected system folder blocked: {raw_p}")
        return
    if not re.match(r"^[A-Za-z]:[/\\]", cleaned):
        raise ValueError(f"Restore destination must be an absolute drive-qualified path: {raw_p}")
    wlow = os.path.normpath(cleaned).rstrip("\\").lower()
    if len(wlow) <= 3 or wlow == "c:\\users":
        raise ValueError(f"Protected root blocked: {raw_p}")
    for pref in blocked_win_prefixes:
        if wlow == pref or wlow.startswith(pref + "\\"):
            raise ValueError(f"Protected system folder blocked: {raw_p}")

def _assert_no_reparse_ancestors(target_root, dest_file):
    if _is_link_or_junction(target_root):
        raise RuntimeError(f"Refusing restore into symlink or NTFS junction directory: {target_root}")
    cur_d = os.path.dirname(dest_file)
    while cur_d and len(cur_d) >= len(target_root):
        if _is_link_or_junction(cur_d):
            raise RuntimeError(f"Refusing restore through symlink or NTFS junction directory: {cur_d}")
        nxt = os.path.dirname(cur_d)
        if nxt == cur_d:
            break
        cur_d = nxt

def _safe_rel(rel_p):
    norm = (rel_p or "").replace("\\", "/").strip()
    if not norm or norm.startswith("/") or "\x00" in norm:
        raise ValueError(f"Unsafe relative path: {rel_p!r}")
    segs = [s for s in norm.split("/") if s]
    if not segs:
        raise ValueError(f"Unsafe relative path: {rel_p!r}")
    reserved_stems = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
    for s in segs:
        if s in (".", "..") or s.endswith((".", " ")):
            raise ValueError(f"Unsafe path segment: {rel_p!r}")
        if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in s):
            raise ValueError(f"Unsafe filename character in path segment: {rel_p!r}")
        if s.split(".", 1)[0].strip().upper() in reserved_stems:
            raise ValueError(f"Reserved Windows device name in path segment: {rel_p!r}")
    pnorm = posixpath.normpath(norm)
    if pnorm in ("", ".", "..") or pnorm.startswith("../"):
        raise ValueError(f"Path traversal blocked: {rel_p!r}")
    if os.path.splitext(pnorm)[1].lower() in forbidden_exts:
        raise ValueError(f"Driver file extension blocked in archive: {rel_p!r}")
    return segs

def _sha256_bytes(b):
    return hashlib.sha256(b).hexdigest()

def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()

arc_path = os.path.join(backups_dir, archive_name)
if not os.path.isfile(arc_path) or _is_link_or_junction(arc_path):
    print(json.dumps({"ok": False, "error": f"Controller profile archive not found: {archive_name}"}))
    sys.exit(1)

try:
    plan = []
    source_roots = []
    with zipfile.ZipFile(arc_path, "r") as zf:
        if "manifest.json" not in zf.namelist():
            raise RuntimeError("This controller backup is damaged, so nothing was restored.")
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        sources = manifest.get("sources")
        if not isinstance(sources, list) or not sources:
            raise RuntimeError("This controller backup is empty, so nothing was restored.")

        for src in sources:
            label = str(src.get("label") or "Profiles")
            fkey = str(src.get("folder_key") or "")
            target_root = overrides.get(label) or overrides.get(fkey) or str(src.get("source_path") or "")
            _validate_dest(target_root)
            if _is_link_or_junction(target_root):
                raise RuntimeError(f"Refusing restore into symlink or NTFS junction directory: {target_root}")
            source_roots.append((fkey, label, target_root))

            for fentry in (src.get("files") or []):
                rel_p = str(fentry.get("rel_path") or "")
                segs = _safe_rel(rel_p)
                arc_member = str(fentry.get("arcname") or f"{fkey}/{rel_p}")
                _safe_rel(arc_member)
                exp_sha = str(fentry.get("sha256") or "").strip().lower()
                if not re.fullmatch(r"[0-9a-f]{64}", exp_sha):
                    raise RuntimeError(f"A file in this controller backup is damaged ({arc_member}), so the restore was stopped.")
                payload = zf.read(arc_member)
                act_sha = _sha256_bytes(payload).lower()
                if act_sha != exp_sha:
                    raise RuntimeError(f"A file in this controller backup is damaged ({arc_member}), so the restore was stopped.")
                dest_file = os.path.join(target_root, *segs)
                _validate_dest(dest_file)
                _assert_no_reparse_ancestors(target_root, dest_file)
                if _is_link_or_junction(dest_file):
                    raise RuntimeError(f"Refusing restore over symlink or NTFS junction file: {dest_file}")
                plan.append((payload, target_root, dest_file, exp_sha))

    if dry_run:
        print(json.dumps({
            "ok": True,
            "dry_run": True,
            "archive_name": archive_name,
            "file_count": len(plan),
            "targets": [sr[2] for sr in source_roots],
        }))
        sys.exit(0)

    stamp = datetime.datetime.now().astimezone().strftime("%%Y%%m%%d_%%H%%M%%S")
    pre_name = f"pre_restore_{stamp}.zip"
    idx = 1
    while os.path.exists(os.path.join(backups_dir, pre_name)):
        pre_name = f"pre_restore_{stamp}_{idx}.zip"
        idx += 1
    pre_path = os.path.join(backups_dir, pre_name)

    pre_sources = []
    pre_files_total = 0
    pre_bytes_total = 0
    with zipfile.ZipFile(pre_path + ".part", "w", compression=zipfile.ZIP_DEFLATED) as pzf:
        for fkey, label, troot in source_roots:
            f_records = []
            t_bytes = 0
            if os.path.isdir(troot) and not _is_link_or_junction(troot):
                for r, dnames, fs in os.walk(troot):
                    dnames[:] = [dn for dn in dnames if not _is_link_or_junction(os.path.join(r, dn))]
                    for fn in sorted(fs):
                        if os.path.splitext(fn)[1].lower() in forbidden_exts:
                            continue
                        fp = os.path.join(r, fn)
                        if _is_link_or_junction(fp):
                            continue
                        rel = os.path.relpath(fp, troot).replace("\\", "/")
                        sz = int(os.path.getsize(fp))
                        arc_m = f"{fkey}/{rel}"
                        dig = _sha256_file(fp)
                        pzf.write(fp, arcname=arc_m)
                        f_records.append({
                            "arcname": arc_m,
                            "rel_path": rel,
                            "original_path": fp,
                            "bytes": sz,
                            "sha256": dig,
                        })
                        t_bytes += sz
            pre_sources.append({
                "folder_key": fkey,
                "label": label,
                "source_path": troot,
                "file_count": len(f_records),
                "total_bytes": t_bytes,
                "files": f_records,
            })
            pre_files_total += len(f_records)
            pre_bytes_total += t_bytes
        pzf.writestr("manifest.json", json.dumps({
            "archive_name": pre_name,
            "kind": "pre_restore",
            "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "total_files": pre_files_total,
            "total_bytes": pre_bytes_total,
            "sources": pre_sources,
        }, indent=2) + "\n")
    os.replace(pre_path + ".part", pre_path)

    import stat as _stat
    pid = os.getpid()
    staged = []
    prior_snaps = []
    try:
        for s_idx, (payload, target_root, dest_file, exp_sha) in enumerate(plan):
            _assert_no_reparse_ancestors(target_root, dest_file)
            os.makedirs(os.path.dirname(os.path.abspath(dest_file)), exist_ok=True)
            _assert_no_reparse_ancestors(target_root, dest_file)
            if _is_link_or_junction(dest_file):
                raise RuntimeError(f"Refusing restore over symlink or NTFS junction file: {dest_file}")
            tmp_f = dest_file + f".ally_cp.{pid}.{s_idx}.tmp"
            staged.append((tmp_f, dest_file))
            with open(tmp_f, "wb") as wfh:
                wfh.write(payload)
                wfh.flush()
                os.fsync(wfh.fileno())
            if _sha256_file(tmp_f).lower() != exp_sha:
                raise RuntimeError(f"Staged restore SHA-256 verification failed for {dest_file}")
        for tmp_f, dest_file in staged:
            prev_b = None
            prev_m = None
            if os.path.isfile(dest_file) and not _is_link_or_junction(dest_file):
                prev_m = os.stat(dest_file).st_mode
                with open(dest_file, "rb") as pfh:
                    prev_b = pfh.read()
                try:
                    os.chmod(dest_file, _stat.S_IWRITE | _stat.S_IRUSR)
                except OSError:
                    pass
            prior_snaps.append((dest_file, prev_b, prev_m))
            os.replace(tmp_f, dest_file)
    except BaseException:
        for tmp_f, _ in staged:
            try:
                if os.path.isfile(tmp_f):
                    os.chmod(tmp_f, _stat.S_IWRITE | _stat.S_IRUSR)
                    os.remove(tmp_f)
            except OSError:
                pass
        for rb_i, (dest_file, prev_b, prev_m) in enumerate(reversed(prior_snaps)):
            try:
                if os.path.exists(dest_file):
                    try:
                        os.chmod(dest_file, _stat.S_IWRITE | _stat.S_IRUSR)
                    except OSError:
                        pass
                if prev_b is None:
                    if os.path.isfile(dest_file) and not _is_link_or_junction(dest_file):
                        os.remove(dest_file)
                else:
                    rb_tmp = dest_file + f".ally_cp_rb.{pid}.{rb_i}.tmp"
                    with open(rb_tmp, "wb") as rbfh:
                        rbfh.write(prev_b)
                    os.replace(rb_tmp, dest_file)
                    if prev_m is not None:
                        try:
                            os.chmod(dest_file, prev_m)
                        except OSError:
                            pass
            except OSError:
                pass
        raise

    print(json.dumps({
        "ok": True,
        "dry_run": False,
        "archive_name": archive_name,
        "pre_restore_archive": pre_name,
        "restored_count": len(plan),
    }))
except Exception as exc:
    print(json.dumps({"ok": False, "error": str(exc)}))
    sys.exit(1)
""" % (  # noqa: UP031
        json.dumps(backups_dir),
        json.dumps(safe_archive),
        repr(bool(dry_run)),
        json.dumps(clean_overrides),
    )

    res = transport.run_python(py, timeout=timeout)
    return parse_remote_json_result(
        res, "Controller profile restore failed.", require_ok=True,
        if_lost="Some of the profiles may already be back. Restore the same backup again to be sure.",
    )
