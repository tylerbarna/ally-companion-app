"""Strictly scoped orphaned Steam shader cache and expired companion staging cleaner.

Never scans, touches, or deletes GPU driver caches (DxCache, DxcCache, D3DSCache),
Windows system folders, DeliveryOptimization, Documents, or AppData.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..discovery.paths import discover_environment
from ..safety import (
    LOOK_THEN_RETRY,
    REMOTE_WIN_LONG_PATH_PREAMBLE,
    SafetyViolationError,
    assert_safe_windows_target,
    lost_connection,
)
from ..transport.base import HandheldTransport

FORBIDDEN_CACHE_MARKERS = (
    "\\dxcache",
    "/dxcache",
    "\\dxccache",
    "/dxccache",
    "\\d3dscache",
    "/d3dscache",
    "\\windows\\temp",
    "/windows/temp",
    "\\deliveryoptimization",
    "/deliveryoptimization",
    "\\appdata\\",
    "/appdata/",
    "\\documents\\",
    "/documents/",
)


def _validate_shadercache_library_root(raw_path: str) -> str:
    cleaned = (raw_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise SafetyViolationError("Path cannot be empty.")
    if cleaned.startswith("/") and not cleaned.startswith("//"):
        base_posix = assert_safe_windows_target(cleaned)
        sc_probe = f"{base_posix.rstrip('/')}/steamapps/shadercache"
        assert_safe_windows_target(sc_probe)
        return base_posix
    trimmed_win = cleaned.replace("/", "\\").rstrip("\\")
    sc_probe_win = f"{trimmed_win}\\steamapps\\shadercache"
    assert_safe_windows_target(sc_probe_win)
    if len(trimmed_win) == 2 and trimmed_win[1] == ":" and trimmed_win[0].isalpha():
        return f"{trimmed_win.upper()}\\"
    return trimmed_win


def preview_or_clean_orphaned_caches(
    transport: HandheldTransport,
    *,
    dry_run: bool = True,
    preferred_data_root: str = "",
    staging_max_age_hours: float = 24.0,
    timeout: int = 45,
    only_paths: list[str] | None = None,
) -> dict:
    """Preview or clean uninstalled Steam ``steamapps/shadercache/<appid>`` and expired ``.ally_staging`` folders.

    Args:
        transport: Active handheld transport.
        dry_run: When True, returns reclaimable items and byte totals without deleting anything.
        preferred_data_root: Optional companion backup root path override.
        staging_max_age_hours: Minimum age in hours before an ``.ally_staging/*`` folder is eligible for cleanup.
        timeout: Remote Python execution timeout in seconds.
        only_paths: When given, folders that are not in this list are left alone, for example because the person has not seen them.
    """
    env = discover_environment(transport, preferred_data_root=preferred_data_root)

    raw_libs = list(env.steam_libraries)
    if env.steam_path.strip() and env.steam_path.strip() not in raw_libs:
        raw_libs.insert(0, env.steam_path.strip())

    safe_libs: list[str] = []
    appid_scan_libs: list[str] = []
    for lib in raw_libs:
        raw_clean = (lib or "").strip()
        if not raw_clean or "\x00" in raw_clean or raw_clean.startswith(("\\\\", "//")):
            continue
        if ".." not in Path(raw_clean.replace("\\", "/")).parts and raw_clean not in appid_scan_libs:
            appid_scan_libs.append(raw_clean)
        try:
            validated = _validate_shadercache_library_root(raw_clean)
        except SafetyViolationError:
            continue
        if validated not in safe_libs:
            safe_libs.append(validated)

    archive_roots: list[str] = list(appid_scan_libs)
    for vol in env.volumes:
        if not isinstance(vol, dict):
            continue
        vlet = str(vol.get("letter") or "").strip().upper().rstrip(":\\/")
        if len(vlet) == 1 and vlet.isalpha():
            cand_arch = f"{vlet}:\\SteamArchive"
            if cand_arch not in archive_roots:
                archive_roots.append(cand_arch)

    staging_root = ""
    if env.backup_root.strip():
        raw_bkp = env.backup_root.strip()
        if raw_bkp.startswith("/") and not raw_bkp.startswith("//"):
            clean_backup = assert_safe_windows_target(f"{raw_bkp.rstrip('/')}/.ally_staging")
            staging_root = clean_backup
            posix_arch = str(Path(raw_bkp.rstrip("/")).parent / "SteamArchive")
            if posix_arch not in archive_roots:
                archive_roots.append(posix_arch)
        else:
            trimmed_backup = raw_bkp.replace("/", "\\").rstrip("\\")
            staging_root = assert_safe_windows_target(f"{trimmed_backup}\\.ally_staging")

    ttl_seconds = max(0.0, float(staging_max_age_hours) * 3600.0)

    py = (
        "import glob, json, os, re, shutil, stat, tempfile, time\n"
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + r"""
steam_libs = %s
archive_roots = %s
staging_root = %s
ttl_sec = %s
dry_run = %s
forbidden_markers = %s
only_paths = json.loads(%s)

def _strip_lp(p):
    s = str(p or "")
    if s[:8].upper() in ("\\\\?\\UNC\\", "//?/UNC/"):
        return "\\\\" + s[8:].lstrip("\\/").replace("/", "\\")
    if s.startswith(("\\\\?\\", "//?/")):
        return s[4:].replace("/", "\\")
    return s

def _norm_real(p):
    rp = os.path.realpath(lp(p) if os.name == "nt" else p)
    return os.path.normcase(_strip_lp(rp))

try:
    _SYS_TEMP_NORM = _norm_real(tempfile.gettempdir()).rstrip("\\/")
except OSError:
    _SYS_TEMP_NORM = ""
"""
        + r"""
def _clear_ro(func, path, _exc_info):
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass

_STRICT_MARKERS = tuple(m for m in forbidden_markers if "appdata" not in m)
_APPDATA_MARKERS = tuple(m for m in forbidden_markers if "appdata" in m)

def _is_forbidden(path_str):
    low = (path_str or "").lower()
    if any(tok in low for tok in _STRICT_MARKERS):
        return True
    check_str = low
    if _SYS_TEMP_NORM:
        norm_p = os.path.normcase(_strip_lp(os.path.abspath(str(path_str or ""))))
        prefix = _SYS_TEMP_NORM + os.sep
        if norm_p.startswith(prefix):
            rel_tail = norm_p[len(prefix):]
            if os.sep in rel_tail or "/" in rel_tail:
                check_str = os.sep + rel_tail.lower()
    return any(tok in check_str for tok in _APPDATA_MARKERS)

def _is_reparse_or_link(p):
    try:
        if not p:
            return False
        if os.path.islink(p):
            return True
        st = os.lstat(p)
        return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return False

def _dir_stats(root):
    files = 0
    total = 0
    if _is_reparse_or_link(root):
        return 0, 0
    for r, dnames, fs in os.walk(root):
        dnames[:] = [d for d in dnames if not _is_reparse_or_link(os.path.join(r, d))]
        for f in fs:
            p = os.path.join(r, f)
            if not _is_reparse_or_link(p):
                try:
                    total += int(os.path.getsize(p))
                    files += 1
                except OSError:
                    pass
    return files, total

installed_ids = set()
for lib in list(steam_libs) + list(archive_roots):
    if os.name == "nt" and str(lib or "").strip().startswith(("/", "\\")):
        continue
    sa = os.path.join(lib, "steamapps")
    if not os.path.isdir(sa):
        continue
    vdf_p = os.path.join(sa, "libraryfolders.vdf")
    if os.path.isfile(vdf_p) and not os.path.islink(vdf_p):
        try:
            with open(vdf_p, "r", encoding="utf-8", errors="replace") as vfh:
                vdf_txt = vfh.read(262144)
            for apps_match in re.finditer(r'"apps"\s*\{([^{}]*)\}', vdf_txt, flags=re.I | re.S):
                for aid in re.findall(r'"(\d{1,12})"\s+"[^"]*"', apps_match.group(1)):
                    installed_ids.add(aid)
        except OSError:
            pass
    for acf in glob.glob(os.path.join(glob.escape(sa), "appmanifest_*.acf")):
        m = re.search(r"^appmanifest_(\d{1,12})\.acf$", os.path.basename(acf), flags=re.I)
        if m:
            installed_ids.add(m.group(1))
        try:
            with open(acf, "r", encoding="utf-8", errors="replace") as afh:
                head = afh.read(4096)
            am = re.search(r'"appid"\s+"(\d{1,12})"', head)
            if am:
                installed_ids.add(am.group(1))
        except OSError:
            pass

items = []
seen_paths = set()
expected_roots = {}

for lib in steam_libs:
    if os.name == "nt" and str(lib or "").strip().startswith(("/", "\\")):
        continue
    if _is_forbidden(lib):
        continue
    sc_root = os.path.join(lib, "steamapps", "shadercache")
    if not os.path.isdir(sc_root) or _is_reparse_or_link(sc_root):
        continue
    real_sc_root = _norm_real(sc_root)
    if _is_forbidden(real_sc_root):
        continue
    try:
        entries = sorted(os.listdir(sc_root))
    except OSError:
        continue
    for entry in entries:
        if not re.fullmatch(r"\d{1,12}", entry) or entry in installed_ids:
            continue
        if int(entry) >= 2 ** 31:
            continue  # A shortcut to a game from outside Steam. It has no manifest, so it may well be in use.
        full = os.path.join(sc_root, entry)
        if _is_forbidden(full) or _is_reparse_or_link(full) or not os.path.isdir(full):
            continue
        real_full = _norm_real(full)
        if _is_forbidden(real_full):
            continue
        if os.path.commonpath([real_sc_root, real_full]) != real_sc_root or real_full == real_sc_root:
            continue
        if real_full in seen_paths:
            continue
        seen_paths.add(real_full)
        expected_roots[full] = real_sc_root
        fcnt, fbytes = _dir_stats(full)
        if not fcnt:
            continue
        items.append({
            "kind": "orphaned_steam_shadercache",
            "appid": entry,
            "library": lib,
            "path": full,
            "files": fcnt,
            "bytes": fbytes,
        })

now = time.time()
if (
    staging_root
    and not _is_forbidden(staging_root)
    and os.path.basename(staging_root.rstrip("\\/")) == ".ally_staging"
    and os.path.isdir(staging_root)
    and not _is_reparse_or_link(staging_root)
):
    real_stage_root = _norm_real(staging_root)
    if not _is_forbidden(real_stage_root):
        try:
            st_entries = sorted(os.listdir(staging_root))
        except OSError:
            st_entries = []
    else:
        st_entries = []
    for entry in st_entries:
        if not entry or entry in (".", ".."):
            continue
        full = os.path.join(staging_root, entry)
        if _is_forbidden(full) or _is_reparse_or_link(full) or not os.path.isdir(full):
            continue
        real_full = _norm_real(full)
        if _is_forbidden(real_full):
            continue
        if os.path.commonpath([real_stage_root, real_full]) != real_stage_root or real_full == real_stage_root:
            continue
        if real_full in seen_paths:
            continue
        ts_epoch = None
        meta_p = os.path.join(full, "meta.json")
        if os.path.isfile(meta_p) and not _is_reparse_or_link(meta_p):
            try:
                with open(meta_p, "r", encoding="utf-8") as mfh:
                    m_obj = json.loads(mfh.read(16384))
                if isinstance(m_obj, dict):
                    raw_ts = m_obj.get("updated_at_epoch")
                    if raw_ts is None:
                        raw_ts = m_obj.get("created_at_epoch")
                    if raw_ts is not None:
                        ts_epoch = float(raw_ts)
            except (OSError, ValueError, TypeError):
                ts_epoch = None
        try:
            eff_mtime = ts_epoch if (ts_epoch is not None and ts_epoch > 0) else os.path.getmtime(full)
            age_sec = max(0.0, now - float(eff_mtime))
        except OSError:
            continue
        if age_sec < ttl_sec:
            continue
        seen_paths.add(real_full)
        expected_roots[full] = real_stage_root
        fcnt, fbytes = _dir_stats(full)
        items.append({
            "kind": "expired_staging",
            "name": entry,
            "path": full,
            "files": fcnt,
            "bytes": fbytes,
            "age_hours": round(age_sec / 3600.0, 2),
        })

if only_paths is not None:
    items = [x for x in items if x["path"] in only_paths]
reclaimable_bytes = sum(int(x["bytes"]) for x in items)
removed_count = 0
freed_bytes = 0
failed_paths = []

if not dry_run:
    for item in items:
        target_p = item["path"]
        failed_paths.append(target_p)
        if _is_forbidden(target_p) or _is_reparse_or_link(target_p) or not os.path.isdir(target_p):
            continue
        real_target = _norm_real(target_p)
        exp_root = expected_roots.get(target_p, "")
        if _is_forbidden(real_target) or not exp_root:
            continue
        try:
            if os.path.commonpath([exp_root, real_target]) != exp_root or real_target == exp_root:
                continue
            shutil.rmtree(lp(target_p) if os.name == "nt" else target_p, onerror=_clear_ro)
            if not os.path.exists(target_p):
                removed_count += 1
                freed_bytes += int(item["bytes"])
                failed_paths.remove(target_p)
        except (OSError, ValueError):
            pass

ok = not (failed_paths and removed_count == 0)
print(json.dumps({
    "ok": ok,
    **({} if ok else {"error": f"None of the {len(items)} folder(s) could be removed; they may be in use."}),
    "dry_run": dry_run,
    "failed_count": len(failed_paths),
    "failed_paths": failed_paths,
    "items": items,
    "candidates": items,
    "reclaimable_bytes": reclaimable_bytes,
    "candidate_bytes": reclaimable_bytes,
    "removed_count": removed_count,
    "freed_bytes": freed_bytes,
    "installed_appid_count": len(installed_ids),
}))
"""
    ) % (
        json.dumps(safe_libs),
        json.dumps(archive_roots),
        json.dumps(staging_root),
        repr(ttl_seconds),
        repr(bool(dry_run)),
        json.dumps(list(FORBIDDEN_CACHE_MARKERS)),
        json.dumps(json.dumps(only_paths)),
    )

    res = transport.run_python(py, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        return {
            "ok": False,
            "dry_run": bool(dry_run),
            "error": lost_connection(
                res, LOOK_THEN_RETRY if dry_run else "Some of the leftovers may already be gone. Scan again to see."
            )
            or (res.stderr or "Orphaned cache scan failed.").strip(),
            "items": [],
            "candidates": [],
            "reclaimable_bytes": 0,
            "candidate_bytes": 0,
        }
    try:
        parsed = json.loads(res.stdout)
    except json.JSONDecodeError:
        return {
            "ok": False,
            "dry_run": bool(dry_run),
            "error": "Malformed JSON output from orphaned cache scan.",
            "items": [],
            "candidates": [],
            "reclaimable_bytes": 0,
            "candidate_bytes": 0,
        }
    if not isinstance(parsed, dict):
        return {
            "ok": False,
            "dry_run": bool(dry_run),
            "error": "Unexpected response shape from orphaned cache scan.",
            "items": [],
            "candidates": [],
            "reclaimable_bytes": 0,
            "candidate_bytes": 0,
        }
    return parsed
