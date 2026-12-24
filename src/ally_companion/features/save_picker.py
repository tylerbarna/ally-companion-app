"""Find every game's saves, show which ones Steam or Xbox already keep online, and back up only the chosen ones."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ..config import CompanionConfig
from ..discovery.paths import discover_environment
from ..jobs import ProgressReporter
from ..safety import REMOTE_WIN_LONG_PATH_PREAMBLE, SafetyViolationError
from ..sync import _atomic_write_json, synced_device_dir
from ..transport.base import HandheldTransport
from .emudeck import REMOTE_SAVE_COPY_SNIPPET, SAVE_BACKUP_TIMEOUT_SECONDS
from .saves import FIND_LUDUSAVI_SNIPPET, _saves_backup_dir, run_save_backup

EMULATOR_ENTRY = "EmuDeck Saves"
SCAN_FILE = "save_scan.json"
# Naming a dozen games takes Ludusavi under two seconds, and gives a progress bar something true to show.
GAMES_PER_BATCH = 12

_SCAN_SNIPPET = r"""
import glob, re, subprocess
emu_roots = %s
force_native = %s
only = json.loads(%s)
skipped, links = [], []

def _stat(p):
    try:
        st = os.stat(p)
        return [p.replace("\\", "/"), int(st.st_size), int(st.st_mtime)]
    except OSError:
        return None

out = {"engine": "native_folders", "ludusavi_json": "", "error": "", "files": {}, "registry": [], "unknown": []}

def _ask_ludusavi(names):
    proc = subprocess.run(
        [ludusavi, "backup", "--preview", "--api", *(["--", *names] if names else [])],
        text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=900,
    )
    data = json.loads(proc.stdout)
    return data.get("games") or {}, (data.get("errors") or {}).get("unknownGames") or [], proc.returncode

ludusavi = None if force_native else _find_ludusavi()
if ludusavi:
    out["engine"] = "ludusavi"
    try:
        games, unknown, code = _ask_ludusavi(only)
        # One name it does not know, and Ludusavi looks at no game at all. So it is asked again without that name.
        if only and unknown:
            out["unknown"] = [n for n in only if n in unknown]
            only = [n for n in only if n not in unknown]
            games, unknown, code = _ask_ludusavi(only) if only else ({}, [], 0)
        if code and not games and (only or unknown):
            raise ValueError(f"it stopped with code {code}")
        for name, info in games.items():
            if str(info.get("decision") or "").lower() == "ignored":
                continue
            rows = [_stat(p) for p in (info.get("files") or {})]
            out["files"][name] = [r for r in rows if r]
            if info.get("registry"):
                out["registry"].append(name)
    except (OSError, ValueError, AttributeError, subprocess.TimeoutExpired) as exc:
        out["error"] = f"Ludusavi could not list your saves: {exc}"
else:
    up, appdata = os.environ.get("USERPROFILE", ""), os.environ.get("APPDATA", "")
    for label, folder in (
        ("Documents Saves", os.path.join(up, "Documents", "My Games")),
        ("Saved Games", os.path.join(up, "Saved Games")),
        ("Stardew Valley", os.path.join(appdata, "StardewValley", "Saves")),
    ):
        rows = [_stat(f[0]) for f in _scan_save_tree(folder, skipped, links)[0]] if up and appdata else []
        if rows:
            out["files"][label] = [r for r in rows if r]

emulators = []
out["emulator_folders"] = [os.path.join(root, "saves").replace("\\", "/") for root in emu_roots]
for root in emu_roots:
    emulators.extend(_stat(f[0]) for f in _scan_save_tree(os.path.join(root, "saves"), skipped, links)[0])
out["emulators"] = [r for r in emulators if r]
# These are not followed, so a backup of the emulators has to name them.
out["emulators_left_out"] = [p for p in links + [s["path"] for s in skipped] if any(p.startswith(r) for r in emu_roots)] if emulators else []

out["steam"] = {}
steam_roots = [os.path.join(os.environ.get("ProgramFiles(x86)", ""), "Steam")]
try:
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
        steam_roots.append(str(winreg.QueryValueEx(key, "SteamPath")[0]))
except (ImportError, OSError):
    pass
for root in steam_roots:
    for path in glob.glob(os.path.join(glob.escape(root), "userdata", "*", "*", "remotecache.vdf")):
        try:
            with open(path, encoding="utf-8", errors="replace") as fh:
                out["steam"][path.replace("\\", "/").lower()] = fh.read(4 * 1024 * 1024)
        except OSError:
            continue
print(json.dumps(out))
"""

_COPY_SNIPPET = r"""
import re
backup_dir = %s
folders_in = %s
prefix, extra = json.loads(%s)
whole_only = extra.pop("whole_only", False)

def _leads_elsewhere(path):
    # OneDrive marks its normal files like links too. Only a real link or junction has this bit in its tag.
    st = os.lstat(path)
    return os.path.islink(path) or bool(getattr(st, "st_reparse_tag", 0) & 0x20000000)

def _hash(path):
    h = hashlib.sha256()
    with open(path, "r+b") as fh:
        os.fsync(fh.fileno())  # so that a power cut later cannot leave a list of files that are empty
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()

skipped, folders, snap_dir, snap_id = [], [], "", ""
try:
    os.makedirs(backup_dir, exist_ok=True)
    _require_free_space(backup_dir, sum(int(f["bytes"]) for f in folders_in))
    snap_id = _unique_stamp_name(backup_dir, prefix)
    snap_dir = os.path.join(backup_dir, snap_id)
    os.makedirs(snap_dir)
    for idx, item in enumerate(folders_in):
        root = os.path.normpath(item["root"])
        key = f"{idx}_" + (re.sub(r"[^A-Za-z0-9._-]+", "_", item["game"]).strip("_.") or "saves")
        records = []
        for rel in item["files"]:
            src = os.path.join(root, *rel.split("/"))
            dst = os.path.join(snap_dir, key, *rel.split("/"))
            if not os.path.isfile(src) or _leads_elsewhere(src):
                skipped.append({"path": src, "reason": "it is no longer there"})
                continue
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            try:
                size, digest = _copy_stable(src, lambda: open(dst, "wb"))
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise
                skipped.append({"path": src, "reason": str(exc)})
                if os.path.exists(dst):
                    os.remove(dst)
                continue
            if _hash(dst) != digest:
                raise OSError(f"The backup copy of {src} failed verification.")
            try:
                shutil.copystat(src, dst)  # last, because a read-only file could not be opened above
            except OSError as exc:
                skipped.append({"path": src, "reason": str(exc)})
                os.remove(dst)
                continue
            records.append({"rel_path": rel, "bytes": size, "sha256": digest})
        if records:
            folders.append({
                "label": item["game"], "folder_key": key, "source_path": root, "only_listed_files": True,
                "file_count": len(records), "total_bytes": sum(r["bytes"] for r in records), "files": records,
            })
    if not folders:
        raise OSError("None of the chosen saves could be copied.")
    if skipped and whole_only:
        raise OSError("Some files are still in use, so there is no new backup.")
    manifest = {
        "snapshot_id": snap_id, "kind": "chosen_saves",
        "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "total_games": len({f["label"] for f in folders}),
        "total_files": sum(f["file_count"] for f in folders),
        "total_bytes": sum(f["total_bytes"] for f in folders),
        "skipped_files": skipped, "folders": folders, **extra,
    }
    tmp = os.path.join(snap_dir, "snapshot_manifest.json.tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(manifest, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, os.path.join(snap_dir, "snapshot_manifest.json"))
    print(json.dumps({"ok": True, "snapshot_id": snap_id, "files": manifest["total_files"],
                      "bytes": manifest["total_bytes"], "skipped_files": skipped}))
except OSError as exc:
    if snap_dir and os.path.isdir(snap_dir):
        shutil.rmtree(snap_dir, ignore_errors=True)
    print(json.dumps({"ok": False, "error": str(exc), "skipped_files": skipped}))
"""

# Shared Windows folders. A game's own folder starts below these.
_SHARED_FOLDERS = frozenset({
    "appdata", "common", "documents", "local", "locallow", "my games", "onedrive", "packages", "program files",
    "localstate", "program files (x86)", "programdata", "public", "roaming", "saved games", "steam", "steamapps",
    "steamlibrary", "systemappdata", "userdata", "users",
})
_SAVE_FOLDER = re.compile(r"^(game|my)?[ _-]?(saves?|saved)[ _-]?(games?|data|files?|slots?)?$|^(remote|profiles|minecraftworlds)$")
_ACCOUNT_FOLDER = re.compile(r"^\d{8,}$|^(?=.*\d)[0-9a-f]{8}$|^[0-9a-f]{8}-?([0-9a-f]{4}-?){3}[0-9a-f]{12}$")
_SETTINGS_NAME = re.compile(
    r"\.(cfg|log|vdf|toml|lock|ini)$"
    r"|(^|[^a-z])(pc|user|display|graphics)?(settings?|configs?|options|controls?|keybinds?|keyboard)([^a-z]|$)"
)
_SETTINGS_FOLDER = re.compile(r"^(configs?|settings|logs?|crash(es|reports?)?|(cached)?shaders?|.*cache)$")
_DATE_AT_END = re.compile(r"(?<=\S)\s*\(\d{1,4}[_-]\d{1,2}[_-]\d{2,4}[ _][^()]*\)$")
_CODE = re.compile(r"\d{6,}|(?=.*\d)[0-9A-Fa-f]{6,}")
_SPARE_COPY = re.compile(r"\.(bak|old|tmp|temp)\d*$|[._-](old|bak|backup|temp)(\.[a-z0-9]+)?$")
_STEAM_ENTRY = re.compile(r'"((?:[^"\\]|\\.)+)"\s*\{([^{}]*)\}')
_STEAM_FIELD = re.compile(r'"(\w+)"\s*"([^"]*)"')


def _steam_records(caches: dict[str, str]) -> dict[str, list[dict[str, Any]]]:
    """Index every file Steam has uploaded by its file name, from the ``remotecache.vdf`` texts."""
    by_name: dict[str, list[dict[str, Any]]] = {}
    for cache_path, text in caches.items():
        folder = cache_path.lower().rsplit("/", 1)[0]
        for match in _STEAM_ENTRY.finditer(text or ""):
            fields = dict(_STEAM_FIELD.findall(match[2]))
            key = match[1].replace("\\\\", "/").replace("\\", "/").lower().strip("/")
            if int(fields.get("remotetime") or 0) <= 0:
                continue  # Known to Steam, but never uploaded.
            in_steam_folder = fields.get("root") == "0"
            if not in_steam_folder and "/" not in key:
                continue  # A bare name such as "config.xml" could belong to any game.
            by_name.setdefault(key.rsplit("/", 1)[-1], []).append({
                "ends_with": f"{folder}/remote/{key}" if in_steam_folder else f"/{key}",
                "size": int(fields.get("size") or 0),
                "time": max(int(fields.get("localtime") or 0), int(fields.get("time") or 0)),
            })
    return by_name


def _is_settings(parts: tuple[str, ...]) -> bool:
    *folders, name = (p.lower() for p in parts)
    if "save" in name:
        return False
    return bool(_SETTINGS_NAME.search(name)) or any(_SETTINGS_FOLDER.match(f) for f in folders)


def _cloud(files: list[dict[str, Any]]) -> dict[str, Any]:
    """Say how much of these files Steam or Xbox keeps online."""
    counted = [f for f in files if not f["settings"] and not f["spare"]] or [f for f in files if not f["spare"]] or files
    if not counted:
        return {"state": "none", "label": "No cloud copy found", "detail": "Steam and Xbox show no copy of these saves."}
    steam = [f for f in counted if f["cloud"] in ("steam", "steam_old")]
    old = [f for f in counted if f["cloud"] == "steam_old"]
    xbox = [f for f in counted if f["cloud"] == "xbox"]
    if xbox and len(xbox) + len(steam) == len(counted):
        return {"state": "xbox", "label": "Xbox cloud", "detail": "Xbox saves this online whenever the handheld is connected."}
    if not steam and not xbox:
        return {"state": "none", "label": "No cloud copy found", "detail": "Steam and Xbox show no copy of these saves."}
    if len(steam) + len(xbox) < len(counted):
        have = len(steam) + len(xbox)
        return {"state": "part", "label": "Partly in the cloud", "detail": f"{have} of {len(counted)} save files are online."}
    if old:
        return {
            "state": "old",
            "label": "Steam Cloud is behind",
            "detail": f"{len(old)} of {len(counted)} save files changed after Steam last uploaded them.",
        }
    return {"state": "steam", "label": "Steam Cloud", "detail": "Steam has the latest copy of these saves."}


def _split_saves(files: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group one game's files into the separate saves a person would recognize, such as one farm or one slot."""
    groups: list[dict[str, Any]] = []

    def add(label: str, folder: tuple[str, ...], members: list[dict[str, Any]], kind: str = "save") -> None:
        groups.append({"label": label, "folder": folder, "files": members, "kind": kind})

    def walk(folder: tuple[str, ...], members: list[dict[str, Any]], in_saves: bool) -> None:
        depth = len(folder)
        loose: dict[str, list[dict[str, Any]]] = {}
        children: dict[str, list[dict[str, Any]]] = {}
        for item in members:
            if len(item["parts"]) == depth + 1:
                name = item["parts"][-1]
                loose.setdefault(name.split(".")[0] or name, []).append(item)
            else:
                children.setdefault(item["parts"][depth], []).append(item)
        shared = not folder or _is_shared(folder)
        in_saves = in_saves and not shared
        for name, inside in sorted(children.items()):
            path, low = (*folder, name), name.lower()
            if low == "wgs":
                # Its index file refers to the other files by number, so a part of it is of no use.
                add("Xbox save", path, inside, "xbox")
            elif shared or _is_shared(path) or _SAVE_FOLDER.match(low) or _ACCOUNT_FOLDER.match(low):
                walk(path, inside, in_saves or (not _is_shared(path) and bool(_SAVE_FOLDER.match(low))))
            elif len(children) == 1 and not loose and (not in_saves or low.isdigit()):
                walk(path, inside, in_saves)
            else:
                add(f"Folder {name}" if name.isdigit() else name, path, inside)
        for stem, inside in sorted(loose.items()):
            add(stem, folder, inside)

    walk((), files, False)
    settings = [g for g in groups if g["kind"] == "save" and all(f["settings"] for f in g["files"])]
    if settings:
        groups = [g for g in groups if g not in settings]
        merged = [f for g in settings for f in g["files"]]
        groups.append({"label": "Settings and logs", "folder": settings[0]["folder"], "files": merged, "kind": "settings"})
    return groups


def _readable(label: str) -> str:
    """Drop the codes and dates that some games put in the names of their save files. The page shows the date itself."""
    plain = _DATE_AT_END.sub("", label)
    first, *rest = plain.split("_")
    if not re.search(r"[A-Za-z]", first):
        return plain
    if sum(bool(_CODE.fullmatch(part)) for part in rest) >= 2:
        # For example Save2_1A2B3C4D_1_4F616B_MarkarthVlindrelHall_000008_20200102030405_1_1.
        words = [part for part in rest if not re.fullmatch(r"[0-9A-Fa-f]*\d[0-9A-Fa-f]*", part)]
        return ", ".join([first, *(re.sub(r"(?<=[a-z])(?=[A-Z])", " ", w) for w in words if w)])
    if len(rest) == 1 and re.fullmatch(r"\d{9,10}", rest[0]):
        return first  # Stardew Valley's farms, for example.
    return plain


def _is_shared(folder: tuple[str, ...]) -> bool:
    low = [p.lower() for p in folder]
    if len(low) == 1 or low[-1] in _SHARED_FOLDERS or low[-1].startswith("onedrive"):
        return True
    return low[-2] in ("users", "userdata") or (len(low) > 2 and low[-3] == "userdata")


def build_save_list(raw: dict[str, Any]) -> dict[str, Any]:
    """Turn what the handheld reported into a list of games, their saves, and where else each one is kept."""
    records = _steam_records(raw.get("steam") or {})
    registry = set(raw.get("registry") or [])
    games: list[dict[str, Any]] = []
    for name, rows in sorted((raw.get("files") or {}).items(), key=lambda kv: kv[0].lower()):
        files = []
        for path, size, modified in rows:
            low = path.lower()
            base = low.rsplit("/", 1)[-1]
            cloud = "xbox" if "/systemappdata/wgs/" in low else ""
            for rec in records.get(base, []) if not cloud else []:
                if low.endswith(rec["ends_with"]):
                    same = size == rec["size"] and modified <= rec["time"] + 2
                    cloud = "steam" if same or cloud == "steam" else "steam_old"
            parts = tuple(path.split("/"))
            files.append({
                "path": path, "parts": parts, "size": size, "modified": modified, "cloud": cloud,
                "settings": _is_settings(parts), "spare": bool(_SPARE_COPY.search(base)),
            })
        # Some games keep a second copy of the uploaded file. It is not a missing save. The size and time must match
        # too, because many games use one file name for every slot.
        online = {(f["parts"][-1].lower(), f["size"]): f["modified"] for f in files if f["cloud"]}
        for item in files:
            twin = online.get((item["parts"][-1].lower(), item["size"]))
            item["spare"] = item["spare"] or (not item["cloud"] and twin is not None and abs(twin - item["modified"]) <= 2)
        saves = []
        for group in _split_saves(files):
            folder = "/".join(group["folder"])
            saves.append({
                "id": hashlib.sha256(f"{name}|{folder}|{group['label']}".lower().encode()).hexdigest()[:16],
                "label": _readable(group["label"]),
                "file": group["label"],
                "kind": group["kind"],
                "folder": folder,
                "files": len(group["files"]),
                "bytes": sum(f["size"] for f in group["files"]),
                "modified": max(f["modified"] for f in group["files"]),
                "cloud": _cloud(group["files"]),
                "paths": [f["path"] for f in group["files"]],
            })
        saves.sort(key=lambda s: (s["kind"] == "settings", -s["modified"], s["label"].lower()))
        games.append({
            "name": name,
            "files": len(files),
            "bytes": sum(f["size"] for f in files),
            "modified": max((f["modified"] for f in files), default=0),
            "registry": name in registry,
            "settings_only": bool(files) and all(f["settings"] for f in files),
            "cloud": _cloud(files),
            "saves": saves,
        })
    emulators = raw.get("emulators") or []
    if emulators:
        games.append({
            "name": EMULATOR_ENTRY,
            "files": len(emulators),
            "bytes": sum(r[1] for r in emulators),
            "modified": max(r[2] for r in emulators),
            "registry": False,
            "settings_only": False,
            "cloud": {"state": "none", "label": "No cloud copy found", "detail": "Emulators do not upload saves by themselves."},
            "saves": [],
            "left_out": sorted(str(p).replace("\\", "/") for p in raw.get("emulators_left_out") or []),
            "paths": [r[0] for r in emulators],
            "mark": hashlib.sha256(json.dumps(sorted(emulators)).encode()).hexdigest()[:24],
        })
    return {
        "ok": True, "engine": raw.get("engine") or "", "games": games, "scanned_at": int(time.time()),
        "emulator_folders": raw.get("emulator_folders") or [], "unknown": raw.get("unknown") or [],
    }


def find_saves(
    transport: HandheldTransport,
    *,
    preferred_data_root: str = "",
    custom_emulation_root: str | None = None,
    force_native: bool = False,
    only: Iterable[str] = (),
) -> dict[str, Any]:
    """List every game's saves on the handheld, or quickly those of the games in ``only``. Reads only; writes nothing."""
    env = discover_environment(
        transport, preferred_data_root=preferred_data_root, custom_emulation_root=custom_emulation_root
    )
    code = (
        REMOTE_SAVE_COPY_SNIPPET
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + FIND_LUDUSAVI_SNIPPET
        + _SCAN_SNIPPET % (
            json.dumps(env.emulation_roots), repr(bool(force_native)),
            repr(json.dumps([n for n in only if n != EMULATOR_ENTRY])),
        )
    )
    started = time.monotonic()
    raw = _run(transport, code, 1000, "Your saves could not be listed.")
    if raw.get("error"):
        raise SafetyViolationError(str(raw["error"]))
    return {**build_save_list(raw), "seconds": round(time.monotonic() - started)}


def _run(transport: HandheldTransport, code: str, timeout: int, problem: str) -> dict[str, Any]:
    res = transport.run_python(code, timeout=timeout)
    if not res.ok or not res.stdout.strip():
        raise SafetyViolationError(f"{problem} {(res.stderr or '').strip()[-300:]}".strip())
    try:
        out = json.loads(res.stdout)
    except json.JSONDecodeError as exc:
        raise SafetyViolationError(f"{problem} The handheld sent an answer that makes no sense.") from exc
    return out if isinstance(out, dict) else {}


def for_display(scan: dict[str, Any], skip: Iterable[str] = ()) -> dict[str, Any]:
    """Return the list for the browser, without the individual file paths."""
    left_out = set(skip)
    games = [
        {
            **{k: v for k, v in game.items() if k not in ("paths", "mark", "left_out")},
            "selected": game["name"] not in left_out,
            "saves": [{k: v for k, v in save.items() if k != "paths"} for save in game["saves"]],
        }
        for game in scan.get("games") or []
    ]
    return {**{k: v for k, v in scan.items() if k != "emulator_folders"}, "games": games}


def _scan_path(cfg: CompanionConfig) -> Path:
    return synced_device_dir(cfg=cfg) / SCAN_FILE


def load_scan(cfg: CompanionConfig) -> dict[str, Any]:
    """Return ``{"scan": ..., "skip": [...]}`` from the last visit, or an empty answer."""
    with contextlib.suppress(OSError, ValueError, SafetyViolationError):
        saved = json.loads(_scan_path(cfg).read_text(encoding="utf-8"))
        if isinstance(saved, dict) and isinstance((saved.get("scan") or {}).get("games"), list):
            return {"scan": saved["scan"], "skip": [str(n) for n in saved.get("skip") or []]}
    return {"scan": None, "skip": []}


def store_scan(cfg: CompanionConfig, scan: dict[str, Any], skip: Iterable[str]) -> None:
    """Remember the list and which games were left out, so the next visit starts from there."""
    _atomic_write_json(_scan_path(cfg), {"scan": scan, "skip": sorted(set(skip))})


def back_up_chosen(
    transport: HandheldTransport,
    scan: dict[str, Any],
    *,
    games: list[str],
    parts: dict[str, list[str]] | None = None,
    preferred_data_root: str = "",
    custom_emulation_root: str | None = None,
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    """Back up the chosen games, and for games in ``parts`` only the chosen saves.

    Names and save ids are looked up in ``scan``, so a request can never name a file of its own.
    """
    known = {g["name"]: g for g in scan.get("games") or []}
    chosen_parts = {name: set(ids) for name, ids in (parts or {}).items() if ids}
    unknown = [n for n in [*games, *chosen_parts] if n not in known]
    if unknown:
        raise SafetyViolationError(f"{unknown[0]} is not in the list of saves any more. Choose Check Again.")
    whole = [n for n in dict.fromkeys(games) if n != EMULATOR_ENTRY and n not in chosen_parts]
    folders = _chosen_folders(known, chosen_parts)
    emulators = EMULATOR_ENTRY in games
    if not whole and not folders and not emulators:
        raise SafetyViolationError("Choose at least one game to back up.")

    batches = [whole[i:i + GAMES_PER_BATCH] for i in range(0, len(whole), GAMES_PER_BATCH)]
    total = max(1, len(whole) + len(chosen_parts) + int(emulators))
    done = 0
    problems: list[str] = []
    warnings: list[str] = []
    saved: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    backup_dir = ""

    def step(message: str) -> None:
        if progress is not None:
            progress.raise_if_cancelled()
            progress.update(pct=100.0 * done / total, stage="copying", message=message)

    def one_call(**what: Any) -> None:
        nonlocal backup_dir
        out = run_save_backup(
            transport,
            dry_run=False,
            preferred_data_root=preferred_data_root,
            custom_emulation_root=custom_emulation_root,
            **what,
        )
        backup_dir = str(out.get("backup_dir") or backup_dir)
        saved.extend((out.get("games_summary") or {}).get("games") or [])
        skipped.extend(out.get("skipped_files") or [])
        for note in out.get("warnings") or []:
            if note not in warnings:
                warnings.append(note)
        if not out.get("ok") and not out.get("nothing_to_back_up"):
            error = str(out.get("error") or "Some saves could not be backed up.")
            if error not in problems:
                problems.append(error)

    for batch in batches:
        step(f"{batch[0]} ({done + 1} of {total})")
        one_call(only_games=batch, include_emulators=False)
        done += len(batch)
    if emulators:
        step(f"Emulator saves ({done + 1} of {total})")
        one_call(only_games=[], include_emulators=True)
        done += 1
    if folders:
        step(f"The saves you picked ({done + 1} of {total})")
        env = discover_environment(transport, preferred_data_root=preferred_data_root)
        backup_dir = _saves_backup_dir(env.backup_root)
        if not backup_dir:
            raise SafetyViolationError("Could not find a safe backup folder.")
        out = _run(
            transport, copy_code(backup_dir, folders, "ChosenSaves"), SAVE_BACKUP_TIMEOUT_SECONDS,
            "The saves you picked could not be backed up.",
        )
        if out.get("ok"):
            saved.extend({"name": n, "files": 0, "bytes": 0} for n in chosen_parts)
        else:
            problems.append(str(out.get("error") or "The saves you picked could not be backed up."))
        skipped.extend(out.get("skipped_files") or [])
        for item in out.get("skipped_files") or []:
            problems.append(f"{item.get('path')} was not backed up: {item.get('reason')}.")

    names = {str(g.get("name")) for g in saved}
    missed = [n for n in [*whole, *([EMULATOR_ENTRY] if emulators else [])] if n not in names]
    if missed and not problems:
        warnings.append(f"No save files were found any more for {', '.join(missed[:5])}{' and others' if len(missed) > 5 else ''}.")
    return {
        "ok": not problems and bool(names),
        "backup_dir": backup_dir,
        "games_saved": len(names),
        "games_asked": total,
        "error": " ".join(problems) or ("" if names else "No save files were found, so nothing was backed up."),
        "warnings": warnings,
        "skipped_files": skipped,
    }


def without_left_out(found: dict[str, Any], skip: Iterable[str]) -> dict[str, Any]:
    """Take the games a person unticked out of a backup preview, and name them in ``left_out_games``."""
    left_out = set(skip)
    summary = found.get("games_summary") or {}
    games = summary.get("games") or []
    kept = [g for g in games if g["name"] not in left_out]
    return {
        **found,
        "left_out_games": [g["name"] for g in games if g["name"] in left_out],
        "games_summary": {
            **summary,
            "games": kept,
            "total_games": len(kept),
            "total_bytes": sum(int(g.get("bytes") or 0) for g in kept),
        },
    }


def back_up_found(
    transport: HandheldTransport,
    found: dict[str, Any],
    *,
    skip: Iterable[str] = (),
    preferred_data_root: str = "",
    progress: ProgressReporter | None = None,
) -> dict[str, Any]:
    """Back up every game in a fresh preview except the unticked ones, so games installed since then are included."""
    left_out = set(skip)
    names = [g["name"] for g in (found.get("games_summary") or {}).get("games") or []]
    chosen = [n for n in names if n not in left_out]
    if names and not chosen:
        raise SafetyViolationError(
            "Every game is unticked, so there is nothing to back up. Tick games on the Saves page in Ally Companion."
        )
    if not chosen or (len(chosen) == len(names) and found.get("engine") != "ludusavi"):
        return run_save_backup(transport, dry_run=False, preferred_data_root=preferred_data_root)
    return back_up_chosen(
        transport,
        {"games": [{"name": n, "saves": []} for n in names]},
        games=chosen,
        preferred_data_root=preferred_data_root,
        progress=progress,
    )


def copy_code(backup_dir: str, folders: list[dict[str, Any]], prefix: str, extra: dict[str, Any] | None = None) -> str:
    """Return the code that copies ``folders`` into a new dated backup. ``extra`` is added to what the backup says about itself."""
    return (
        REMOTE_SAVE_COPY_SNIPPET
        + REMOTE_WIN_LONG_PATH_PREAMBLE
        + "\nenable_remote_win_long_paths()\n"
        + _COPY_SNIPPET % (json.dumps(backup_dir), json.dumps(folders), repr(json.dumps([prefix, extra or {}])))
    )


def whole_game(scan: dict[str, Any], game: str) -> list[dict[str, Any]]:
    """Return every save folder and file that ``scan`` lists for one game."""
    known = {g["name"]: g for g in scan.get("games") or []}
    if game not in known:
        raise SafetyViolationError(f"{game} is not in the list of saves any more. Choose Check Again.")
    if game == EMULATOR_ENTRY:
        return _emulator_folders(scan, known[game])
    return _chosen_folders(known, {game: {s["id"] for s in known[game]["saves"]}})


def _emulator_folders(scan: dict[str, Any], entry: dict[str, Any]) -> list[dict[str, Any]]:
    folders = []
    for root in scan.get("emulator_folders") or []:
        files = [p[len(root) + 1:] for p in entry.get("paths") or [] if p.lower().startswith(root.lower() + "/")]
        if files:
            folders.append({"game": EMULATOR_ENTRY, "root": root, "files": files, "bytes": entry["bytes"]})
    return folders


def _chosen_folders(known: dict[str, dict[str, Any]], parts: dict[str, set[str]]) -> list[dict[str, Any]]:
    folders: dict[tuple[str, str], dict[str, Any]] = {}
    for name, ids in parts.items():
        saves = {s["id"]: s for s in known[name]["saves"]}
        if ids - set(saves):
            raise SafetyViolationError(f"The saves for {name} have changed. Choose Check Again.")
        for save_id in sorted(ids):
            save = saves[save_id]
            for path in save["paths"]:
                root = save["folder"] if path.lower().startswith(save["folder"].lower() + "/") else path.rsplit("/", 1)[0]
                item = folders.setdefault((name, root), {"game": name, "root": root, "files": [], "bytes": 0})
                item["files"].append(path[len(root) + 1:])
            # The scan's own sizes are close enough for the free space check.
            folders[(name, root)]["bytes"] += save["bytes"]
    return list(folders.values())


__all__ = [
    "EMULATOR_ENTRY",
    "back_up_chosen",
    "back_up_found",
    "build_save_list",
    "copy_code",
    "find_saves",
    "for_display",
    "load_scan",
    "store_scan",
    "whole_game",
    "without_left_out",
]
