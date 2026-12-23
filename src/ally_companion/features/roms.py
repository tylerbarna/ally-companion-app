"""Lists emulated games on the handheld and adds new ones to the right console folder."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

from ..discovery.paths import discover_environment
from ..safety import (
    REMOTE_WIN_LONG_PATH_PREAMBLE,
    SafetyViolationError,
    parse_remote_json_result,
    validate_single_folder_name,
)
from ..transport.base import HandheldTransport
from .transfers import send_file_to_handheld

MAX_LISTED_GAMES = 6000
MAX_ROM_BYTES = 64 * 1024**3
BIOS_SYSTEM = "bios"
DISC_INDEXES = {".cue", ".gdi", ".ccd"}
DISC_PARTS = (".bin", ".img", ".raw", ".sub")
BIOS_EXTENSIONS = (".bin", ".rom", ".zip", ".dat", ".img", ".pce")

# Used when a console folder has no systeminfo.txt, for example when only RetroArch is installed.
COMMON_SYSTEMS: dict[str, tuple[str, str]] = {
    "atari2600": ("Atari 2600", ".a26 .bin .zip .7z"),
    "dreamcast": ("Sega Dreamcast", ".chd .cue .gdi .m3u .bin"),
    "gamegear": ("Sega Game Gear", ".gg .zip .7z"),
    "gb": ("Nintendo Game Boy", ".gb .zip .7z"),
    "gba": ("Nintendo Game Boy Advance", ".gba .zip .7z"),
    "gbc": ("Nintendo Game Boy Color", ".gbc .zip .7z"),
    "gc": ("Nintendo GameCube", ".iso .rvz .gcm .gcz .ciso .m3u"),
    "genesis": ("Sega Genesis", ".md .gen .smd .bin .zip .7z"),
    "mastersystem": ("Sega Master System", ".sms .zip .7z"),
    "n3ds": ("Nintendo 3DS", ".3ds .3dsx .cci .cxi .app"),
    "n64": ("Nintendo 64", ".z64 .n64 .v64 .zip .7z"),
    "nds": ("Nintendo DS", ".nds .zip .7z"),
    "nes": ("Nintendo Entertainment System", ".nes .zip .7z"),
    "ps2": ("Sony PlayStation 2", ".chd .iso .cso .bin .cue .m3u"),
    "psp": ("Sony PlayStation Portable", ".iso .cso .chd .pbp"),
    "psx": ("Sony PlayStation", ".chd .cue .bin .pbp .m3u .iso .img"),
    "saturn": ("Sega Saturn", ".chd .cue .bin .m3u .iso"),
    "segacd": ("Sega CD", ".chd .cue .bin .iso .m3u"),
    "snes": ("Nintendo SNES (Super Nintendo)", ".sfc .smc .zip .7z"),
    "switch": ("Nintendo Switch", ".nsp .xci .nca .nro"),
    "tg16": ("NEC TurboGrafx-16", ".pce .zip .7z"),
    "wii": ("Nintendo Wii", ".rvz .wbfs .iso .wad .gcz .ciso"),
    "wiiu": ("Nintendo Wii U", ".wua .wud .wux .rpx"),
    "xbox": ("Microsoft Xbox", ".iso .xiso"),
}

_SCAN_PY = r"""
import re, xml.etree.ElementTree as ET

SKIP_DIRS = {"media", "downloaded_images", ".stfolder", ".stversions", "gamelists"}
SKIP_FILES = {"metadata.txt", "systeminfo.txt", "gamelist.xml", "desktop.ini", "thumbs.db", ".ds_store",
              "readme.txt", "readme.md"}

def is_link(p):
    try:
        return os.path.islink(p) or bool(getattr(os.lstat(p), "st_file_attributes", 0) & 0x400)
    except OSError:
        return True

def read_text(p, limit=8000000):
    try:
        with open(p, "r", encoding="utf-8-sig", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return ""

def system_info(sys_dir):
    text = read_text(os.path.join(sys_dir, "systeminfo.txt"), 65536)
    def after(label):
        m = re.search(re.escape(label) + r"\s*\r?\n([^\r\n]+)", text)
        return m.group(1).strip() if m else ""
    exts = sorted({e.lower() for e in after("Supported file extensions:").split() if e.startswith(".")})
    return after("Full system name:"), exts

def titles_for(system):
    out = {}
    for base in es_bases:
        raw = read_text(os.path.join(base, "gamelists", system, "gamelist.xml"))
        if not raw or "<!DOCTYPE" in raw or "<!ENTITY" in raw:
            continue
        body = re.sub(r"^\s*<\?xml[^?]*\?>\s*", "", raw, count=1, flags=re.I)
        try:
            tree = ET.fromstring("<r>" + body + "</r>")
        except ET.ParseError:
            continue
        for game in tree.iter("game"):
            rel = (game.findtext("path") or "").strip().replace("\\", "/")
            name = (game.findtext("name") or "").strip()
            if rel and name:
                out[(rel[2:] if rel.startswith("./") else rel).lower()] = name
        break
    return out

def scan_system(sys_dir, exts):
    # Yields (relative path, bytes, modified time). One disc game is one entry, not one per track.
    found = []
    for folder, dirs, files in os.walk(sys_dir):
        keep = []
        for d in sorted(dirs):
            full = os.path.join(folder, d)
            if d.lower() in SKIP_DIRS or d.startswith(".") or is_link(full):
                continue
            as_game = (exts and os.path.splitext(d)[1].lower() in exts) or os.path.isdir(os.path.join(full, "PS3_GAME"))
            if as_game:
                size = 0
                for r2, _d2, f2 in os.walk(full):
                    for n in f2:
                        try:
                            size += os.stat(os.path.join(r2, n)).st_size
                        except OSError:
                            pass
                found.append((os.path.relpath(full, sys_dir), size, os.stat(full).st_mtime))
            else:
                keep.append(d)
        dirs[:] = keep
        here = {}
        for n in files:
            low = n.lower()
            ext = os.path.splitext(low)[1]
            if low in SKIP_FILES or low.startswith(".") or ".sync-conflict-" in low or ".part." in low:
                continue
            if exts and ext not in exts and ext not in (".bin", ".img", ".raw"):
                continue
            full = os.path.join(folder, n)
            if is_link(full):
                continue
            try:
                st = os.stat(full)
            except OSError:
                continue
            here[low] = (n, ext, int(st.st_size), st.st_mtime)
        parts = {}
        for low, (n, ext, _s, _m) in list(here.items()):
            if ext in (".cue", ".gdi", ".m3u"):
                text = read_text(os.path.join(folder, n), 262144)
                if ext == ".cue":
                    names = re.findall(r'FILE\s+"([^"]+)"', text, flags=re.I)
                elif ext == ".gdi":
                    names = re.findall(r'"([^"]+)"', text) or re.findall(r"^\s*\d+\s+\d+\s+\d+\s+\d+\s+(\S+)", text, flags=re.M)
                else:
                    names = [x.strip() for x in text.splitlines() if x.strip() and not x.startswith("#")]
                parts[low] = [x.replace("\\", "/").split("/")[-1].lower() for x in names]
        hidden = {p for owner, names in parts.items() for p in names if p != owner}
        def total(low, seen):
            if low in seen or low not in here:
                return 0
            seen.add(low)
            return here[low][2] + sum(total(p, seen) for p in parts.get(low, []))
        for low, (n, ext, _s, mtime) in here.items():
            if low in hidden or (exts and ext not in exts):
                continue
            found.append((os.path.relpath(os.path.join(folder, n), sys_dir), total(low, set()), mtime))
    return found

up = os.environ.get("USERPROFILE", "")
rad = os.environ.get("APPDATA", "")
es_bases = [p for p in (
    os.path.join(up, "EmuDeck", "EmulationStation-DE", "ES-DE") if up else "",
    os.path.join(rad, "EmuDeck", "EmulationStation-DE", "ES-DE") if rad else "",
    os.path.join(up, "ES-DE") if up else "",
) if p and os.path.isdir(p)]
"""

_LIST_PY = r"""
def bios_status(root):
    base = os.path.join(root, "bios")
    seen = {}
    for sub in ("", "pcsx2", "pcsx2/bios", "dc"):
        folder = os.path.join(base, *sub.split("/")) if sub else base
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for n in names:
            try:
                st = os.stat(os.path.join(folder, n))
            except OSError:
                continue
            seen[(sub, n.lower())] = int(st.st_size)
    def any_file(test):
        return any(test(n, size) for (_sub, n), size in seen.items())
    return {
        "psx": any_file(lambda n, s: n.endswith(".bin") and s == 524288 and n.startswith(("scph", "ps-", "ps1"))),
        "ps2": any_file(lambda n, s: n.endswith((".bin", ".rom0")) and 4194304 <= s <= 8388608),
        "segacd": any_file(lambda n, s: re.match(r"bios_cd_[uej]\.bin$", n) is not None),
        "saturn": any_file(lambda n, s: n in ("sega_101.bin", "mpr-17933.bin", "saturn_bios.bin")),
        "dreamcast": any_file(lambda n, s: n == "dc_boot.bin"),
        "tg-cd": any_file(lambda n, s: n == "syscard3.pce"),
    }

def list_systems(roms):
    try:
        names = sorted(os.listdir(roms))
    except OSError:
        return []
    return [n for n in names if not n.startswith(".") and os.path.isdir(os.path.join(roms, n))
            and not is_link(os.path.join(roms, n))]

systems, games, others, listed = [], [], [], 0
root = roots[0] if roots else ""
for idx, cur in enumerate(roots):
    roms = os.path.join(cur, "roms")
    if is_link(cur) or not os.path.isdir(roms) or is_link(roms):
        continue
    extra = 0
    for system in list_systems(roms):
        sys_dir = os.path.join(roms, system)
        full_name, exts = system_info(sys_dir)
        found = scan_system(sys_dir, exts)
        if idx:
            extra += len(found)
            continue
        systems.append({"id": system, "name": full_name, "extensions": exts, "count": len(found),
                        "bytes": sum(f[1] for f in found)})
        titles = titles_for(system) if found else {}
        for rel, size, mtime in sorted(found, key=lambda f: f[0].lower()):
            if listed >= limit:
                break
            listed += 1
            key = rel.replace("\\", "/")
            games.append({"system": system, "file": key, "title": titles.get(key.lower(), ""),
                          "bytes": int(size), "modified": int(mtime)})
    if extra:
        others.append({"path": cur, "count": extra})
emulators = []
for base in (os.path.join(rad, "EmuDeck", "Emulators") if rad else "",):
    try:
        emulators = sorted(n for n in os.listdir(base) if os.path.isdir(os.path.join(base, n)))
    except OSError:
        pass
free = None
if root and os.path.isdir(root):
    import shutil
    free = int(shutil.disk_usage(root).free)
print(json.dumps({"ok": True, "root": root, "systems": systems, "games": games, "other_folders": others,
                  "bios": bios_status(root) if root else {}, "emulators": emulators, "free_bytes": free}))
"""

BIOS_CONSOLES = {
    "psx": ("PlayStation", "Usually named like scph5501.bin"),
    "ps2": ("PlayStation 2", "One 4 MB .bin file"),
    "segacd": ("Sega CD", "bios_CD_U.bin, bios_CD_E.bin or bios_CD_J.bin"),
    "saturn": ("Sega Saturn", "sega_101.bin or mpr-17933.bin"),
    "dreamcast": ("Dreamcast", "dc_boot.bin. Many games also run without it"),
    "tg-cd": ("TurboGrafx-CD", "syscard3.pce"),
}


def _clean_title(file_name: str) -> str:
    stem = PurePosixPath(file_name).stem
    return re.sub(r"\s*[(\[].*$", "", stem).strip() or stem


def accepted_types(extensions: list[str]) -> list[str]:
    """Console lists may name only the .cue file, but the disc's other parts have to be copied as well."""
    exts = [e.lower() for e in extensions]
    return exts + [p for p in DISC_PARTS if DISC_INDEXES & set(exts) and p not in exts]


def _remote_header() -> str:
    return "import json, os\n" + REMOTE_WIN_LONG_PATH_PREAMBLE + "\nenable_remote_win_long_paths()\n" + _SCAN_PY


def list_rom_library(
    transport: HandheldTransport,
    preferred_data_root: str = "",
    *,
    limit: int = MAX_LISTED_GAMES,
    timeout: int = 90,
) -> dict[str, Any]:
    """Return the consoles, games and system files in the handheld's emulation folder (read-only)."""
    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    py = (
        _remote_header()
        + f"roots = {json.dumps(list(env.emulation_roots))}\nlimit = {max(1, int(limit))}\n"
        + _LIST_PY
    )
    raw = parse_remote_json_result(
        transport.run_python(py, timeout=timeout), "Could not read the games on the handheld.", require_ok=True
    )
    return shape_library(raw)


def shape_library(raw: dict[str, Any]) -> dict[str, Any]:
    """Add readable names, and offer common consoles when the emulation folder has no console folders yet."""
    systems = []
    for item in raw.get("systems") or []:
        sys_id = str(item.get("id") or "")
        common_name, common_exts = COMMON_SYSTEMS.get(sys_id, ("", ""))
        exts = [str(e) for e in item.get("extensions") or []] or common_exts.split()
        # Shortcut folders such as "steam" and "desktop" hold links, not games that can be copied over.
        accepts = bool(exts) and not set(exts) <= {".desktop", ".sh", ".ps3", ".ps3dir"}
        systems.append(
            {
                "id": sys_id,
                "name": str(item.get("name") or "") or common_name or sys_id,
                "extensions": accepted_types(exts),
                "accepts_uploads": accepts,
                "count": int(item.get("count") or 0),
                "bytes": int(item.get("bytes") or 0),
            }
        )
    have = {s["id"] for s in systems}
    if raw.get("root") and not any(s["accepts_uploads"] for s in systems):
        systems += [
            {"id": k, "name": n, "extensions": accepted_types(e.split()), "accepts_uploads": True, "count": 0, "bytes": 0}
            for k, (n, e) in COMMON_SYSTEMS.items()
            if k not in have
        ]
    systems.sort(key=lambda s: s["name"].lower())
    games = [
        {**g, "title": str(g.get("title") or "") or _clean_title(str(g.get("file") or ""))}
        for g in raw.get("games") or []
    ]
    total = sum(s["count"] for s in systems)
    found = dict(raw.get("bios") or {})
    return {
        "ok": True,
        "root": str(raw.get("root") or ""),
        "systems": systems,
        "games": games,
        "total_games": total,
        "total_bytes": sum(s["bytes"] for s in systems),
        "truncated": total > len(games),
        "other_folders": list(raw.get("other_folders") or []),
        "emulators": list(raw.get("emulators") or []),
        "free_bytes": raw.get("free_bytes"),
        "bios": [
            {"system": key, "name": name, "hint": hint, "found": bool(found.get(key))}
            for key, (name, hint) in BIOS_CONSOLES.items()
        ],
    }


def check_file_type(system: str, filename: str, extensions: list[str]) -> None:
    """Refuse a file the console's emulator would not show, before anything is copied."""
    ext = Path(filename).suffix.lower()
    allowed = {e.lower() for e in extensions}
    if ext not in allowed:
        listed = " ".join(sorted(allowed)) or "none"
        raise SafetyViolationError(f"{system} does not use {ext or 'files without an extension'}. It accepts: {listed}")


def _send_new_file(transport: HandheldTransport, **kwargs: Any) -> dict[str, Any]:
    try:
        return send_file_to_handheld(transport, **kwargs)
    except SafetyViolationError as exc:
        if "already exists" in str(exc):
            raise SafetyViolationError("This file is already on the handheld, so it was not copied.") from exc
        raise


def add_rom(
    transport: HandheldTransport,
    *,
    local_path: str | Path,
    system: str,
    preferred_data_root: str = "",
    progress: Any | None = None,
    timeout: int = 40,
) -> dict[str, Any]:
    """Copy one game (or system file) into its console folder. An existing file is never replaced."""
    clean = validate_single_folder_name(system, "console folder")
    src = Path(local_path)
    if clean == BIOS_SYSTEM:
        check_file_type("The system files folder", src.name, list(BIOS_EXTENSIONS))
        return _send_new_file(
            transport,
            local_path=src,
            root_id="emulation_bios",
            rel_dir="dc" if src.name.lower().startswith("dc_") else "",
            preferred_data_root=preferred_data_root,
            progress=progress,
        )

    env = discover_environment(transport, preferred_data_root=preferred_data_root)
    if not env.emulation_roots:
        raise SafetyViolationError("No emulation folder was found on the handheld. Follow the setup guide first.")
    py = (
        _remote_header()
        + f"sys_dir = os.path.join({json.dumps(env.emulation_roots[0])}, 'roms', {json.dumps(clean)})\n"
        + "name, exts = system_info(sys_dir)\n"
        + "print(json.dumps({'ok': True, 'exists': os.path.isdir(sys_dir), 'name': name, 'extensions': exts}))\n"
    )
    info = parse_remote_json_result(
        transport.run_python(py, timeout=timeout), "Could not check the console folder.", require_ok=True
    )
    common_name, common_exts = COMMON_SYSTEMS.get(clean, ("", ""))
    if not info.get("exists") and not common_name:
        raise SafetyViolationError(f"There is no '{clean}' console folder on the handheld.")
    exts = [str(e) for e in info.get("extensions") or []] or common_exts.split()
    check_file_type(str(info.get("name") or "") or common_name or clean, src.name, accepted_types(exts))
    return _send_new_file(
        transport,
        local_path=src,
        root_id="emulation_roms",
        rel_dir=clean,
        preferred_data_root=preferred_data_root,
        progress=progress,
    )
