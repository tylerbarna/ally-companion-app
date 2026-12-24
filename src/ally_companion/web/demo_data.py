"""Sample captures and mods shown in Preview Mode, so every screen can be tried without a handheld."""

from __future__ import annotations

import base64
import functools
import math
import struct
import time
import zlib
from datetime import datetime, timedelta
from typing import Any

from ..features.battery import evaluate_bag_safety
from ..features.presets import PRESET_DEFINITIONS
from ..features.roms import COMMON_SYSTEMS, shape_library
from ..features.save_picker import build_save_list
from ..features.travel import evaluate_travel_readiness

_WIDTH, _HEIGHT = 960, 540

# (media_id, source, label, game, filename, kind, hours ago, sky top, sky bottom, hills)
_CAPTURES = (
    ("med_0123456789abcdef0123", "steam", "Steam Screenshots", "Stardew Valley", "20261221193000_1.png", "screenshot", 3,
     (38, 70, 130), (250, 178, 120), (34, 92, 66)),
    ("med_0123456789abcdef0124", "steam", "Steam Screenshots", "Cyberpunk 2077", "20261220221500_1.png", "screenshot", 26,
     (22, 12, 52), (232, 64, 140), (18, 20, 44)),
    ("med_0123456789abcdef0125", "windows_screenshots", "Windows Screenshots", "Halo Infinite", "Screenshot 2026-12-20.png",
     "screenshot", 31, (92, 150, 196), (224, 236, 232), (74, 98, 88)),
    ("med_0123456789abcdef0126", "game_bar", "Game Bar", "Stardew Valley", "Stardew Valley 2026-12-19.mp4", "clip", 55,
     (0, 0, 0), (0, 0, 0), (0, 0, 0)),
    ("med_0123456789abcdef0127", "steam", "Steam Screenshots", "Stardew Valley", "20261218090000_1.png", "screenshot", 80,
     (120, 186, 226), (246, 244, 206), (86, 142, 70)),
)


def demo_captures() -> list[dict[str, Any]]:
    now = time.time()
    items = []
    for media_id, source, label, game, filename, kind, hours, *_colors in _CAPTURES:
        ext = "." + filename.rsplit(".", 1)[1]
        items.append({
            "media_id": media_id,
            "source": source,
            "source_label": label,
            "game_name": game,
            "title": game,
            "export_folder": game,
            "filename": filename,
            "kind": kind,
            "extension": ext,
            "mime_type": "image/png" if kind == "screenshot" else "video/mp4",
            "size_bytes": len(demo_capture_png(media_id)) if kind == "screenshot" else 48 * 1024**2,
            "captured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now - hours * 3600)),
        })
    return items


@functools.lru_cache(maxsize=len(_CAPTURES))
def demo_covers() -> dict[str, str]:
    """Drawn stand-ins for the sample games' covers."""
    drawn = {"steam:413150": "med_0123456789abcdef0123", "steam:1091500": "med_0123456789abcdef0124", "xbox:HaloInfinite": "med_0123456789abcdef0125"}
    return {key: base64.b64encode(demo_capture_png(media_id)).decode("ascii") for key, media_id in drawn.items()}


def demo_rom_covers(roms: list[dict[str, Any]]) -> dict[str, str]:
    """Drawn stand-ins for some of the sample emulated games. The others keep their letter, as on a real handheld."""
    drawn = list(demo_covers().values())
    return {f"rom:{r['system']}/{r['file']}": drawn[n % 3] for n, r in enumerate(roms) if n % 4 != 3}


def demo_capture_png(media_id: str) -> bytes:
    """Draw a small landscape. Raises FileNotFoundError for an unknown or non-image capture."""
    match = next((c for c in _CAPTURES if c[0] == media_id and c[5] == "screenshot"), None)
    if match is None:
        raise FileNotFoundError(f"Demo media thumbnail not found: {media_id}")
    top, bottom, hill = match[7:10]
    seed = int(media_id[-2:], 16)
    ridges = [
        [int(_HEIGHT * base + amp * math.sin(x / width + seed) + amp / 3 * math.sin(x / (width / 3) + seed * 2))
         for x in range(_WIDTH)]
        for base, amp, width in ((0.58, 34, 130), (0.7, 26, 90), (0.83, 18, 60))
    ]
    shades = [bytes(min(255, int(c * f + s * (1 - f))) for c, s in zip(hill, bottom, strict=True)) for f in (0.45, 0.72, 1.0)]
    sun_x, sun_y, sun_r = _WIDTH * (20 + seed % 5 * 14) // 100, int(_HEIGHT * 0.36), 44
    rows = bytearray()
    for y in range(_HEIGHT):
        blend = min(1.0, y / (_HEIGHT * 0.7))
        sky = bytes(int(a + (b - a) * blend) for a, b in zip(top, bottom, strict=True))
        row = bytearray(sky * _WIDTH)
        if abs(y - sun_y) < sun_r:
            half = int(math.sqrt(sun_r**2 - (y - sun_y) ** 2))
            row[(sun_x - half) * 3 : (sun_x + half) * 3] = b"\xff\xf4\xd6" * (2 * half)
        for ridge, shade in zip(ridges, shades, strict=True):
            if y >= min(ridge):
                for x in range(_WIDTH):
                    if y >= ridge[x]:
                        row[x * 3 : x * 3 + 3] = shade
        rows += b"\x00" + row

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    header = struct.pack(">IIBBBBB", _WIDTH, _HEIGHT, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + _chunk(b"IEND", b"")


def new_demo_mods() -> dict[str, list[dict[str, Any]]]:
    """Installed mods per adapter. Each console gets its own copy, so switches work during a preview."""
    def _rows(*mods: tuple[str, str, bool]) -> list[dict[str, Any]]:
        return [{"name": n, "version": v, "enabled": on, "is_dir": True} for n, v, on in mods]

    return {
        "smapi": _rows(
            ("UIInfoSuite2", "2.3.7", True),
            ("ContentPatcher", "2.5.3", True),
            ("Automate", "2.3.2", True),
            ("CJBCheatsMenu", "1.38.0", False),
            ("LookupAnything", "1.50.0", True),
        ),
        "cyberpunk": _rows(("ArchiveXL", "1.21.0", True), ("RED4ext", "1.27.0", True)),
    }


def demo_mod_backups() -> list[dict[str, Any]]:
    now = time.time()

    def _when(hours: int) -> str:
        return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now - hours * 3600))

    return [
        {"backup_id": "20261221_190000_Automate", "mod_name": "Automate", "action": "install",
         "game_name": "Stardew Valley", "created_at": _when(4), "file_count": 12},
        {"backup_id": "20261219_120000_CJBItemSpawner", "mod_name": "CJBItemSpawner", "action": "remove",
         "game_name": "Stardew Valley", "created_at": _when(57), "file_count": 8},
    ]


def demo_mod_profiles(game_id: str) -> list[dict[str, Any]]:
    if game_id != "413150":
        return []
    return [{"profile_name": "Solo farm", "enabled_mods": ["UIInfoSuite2", "ContentPatcher", "Automate", "LookupAnything"]}]


_DEMO_GAMES = {
    "gba": ("Golden Harvest", "Pocket Racer Advance", "Star Courier"),
    "genesis": ("Neon Drift", "Shadow Temple"),
    "n64": ("Cloud Kingdom 64", "Turbo Kart Rally"),
    "nes": ("Castle Quest", "Moon Patrol Deluxe", "Pixel Plumber"),
    "psx": ("Midnight Circuit",),
    "snes": ("Crystal Saga", "Dino Island", "Galaxy Defender", "Super Garden World"),
}


def demo_mod_dir(install_dir: str) -> str:
    """The folder the real app would use for this sample game."""
    return install_dir + ("\\archive\\pc\\mod" if install_dir.endswith("Cyberpunk 2077") else "\\Mods")


def demo_preset_summary(preset_id: str) -> str:
    meta = PRESET_DEFINITIONS.get(preset_id)
    if meta:
        return f"{meta['title']}. {meta['summary']}"
    return "Puts back the power settings that Ally Companion saved before changing them. Settings you changed yourself since then are left alone."


def new_demo_leftovers() -> list[dict[str, Any]]:
    cache = "C:\\Program Files (x86)\\Steam\\steamapps\\shadercache"
    return [
        {"kind": "orphaned_steam_shadercache", "appid": "999001", "path": f"{cache}\\999001", "files": 41, "bytes": 1_340_000_000},
        {"kind": "orphaned_steam_shadercache", "appid": "999002", "path": f"{cache}\\999002", "files": 12, "bytes": 286_000_000},
        {"kind": "expired_staging", "name": "upload_1", "path": "D:\\AllyBackups\\.ally_staging\\upload_1", "files": 1, "bytes": 52_000_000},
    ]


def new_demo_roms() -> list[dict[str, Any]]:
    now = int(time.time())
    return [
        {"system": system, "file": f"{name} (USA){COMMON_SYSTEMS[system][1].split()[0]}", "modified": now - 86400 * (n + 1),
         "bytes": {"psx": 412, "n64": 24, "gba": 12}.get(system, 2) * 1024**2}
        for system, names in _DEMO_GAMES.items()
        for n, name in enumerate(names)
    ]


def demo_rom_library(roms: list[dict[str, Any]]) -> dict[str, Any]:
    # As on a real handheld, the .bin files of a disc game are not listed next to its .cue file.
    discs = {(r["system"], r["file"][:-4]) for r in roms if r["file"].lower().endswith(".cue")}
    roms = [r for r in roms if not (r["file"].lower().endswith(".bin") and (r["system"], r["file"][:-4]) in discs)]
    systems = [
        {"id": key, "name": name, "extensions": exts.split(), "count": sum(1 for r in roms if r["system"] == key),
         "bytes": sum(r["bytes"] for r in roms if r["system"] == key)}
        for key, (name, exts) in COMMON_SYSTEMS.items()
    ]
    return shape_library({
        "root": "D:\\Emulation",
        "systems": systems,
        "games": sorted((dict(r) for r in roms if r["system"] != "bios"), key=lambda r: (r["system"], r["file"])),
        "bios": {"psx": True, "ps2": False},
        "emulators": ["Dolphin-x64", "PCSX2-Qt", "RetroArch", "duckstation", "melonDS"],
        "free_bytes": 312 * 1024**3,
    })


def demo_save_scan() -> dict[str, Any]:
    now, day = int(time.time()), 86400
    home, user = "C:/Users/Player", "C:/Program Files (x86)/Steam/userdata/1001"
    stardew, cyber = f"{home}/AppData/Roaming/StardewValley/Saves", f"{home}/Saved Games/CD Projekt Red/Cyberpunk 2077"
    hades = f"{home}/AppData/Local/Packages/SupergiantGames.Hades/SystemAppData/wgs/000900"
    files = {
        "Balatro": [[f"{home}/AppData/Roaming/Balatro/{n}/save.jkr", 9000, now - day * n] for n in (1, 2)],
        "Cyberpunk 2077": [[f"{cyber}/{slot}/sav.dat", 7 * 1024**2, now - day * n]
                           for n, slot in enumerate(("AutoSave-1", "ManualSave-4", "ManualSave-3", "QuickSave-0"))],
        "Hades": [[f"{hades}/{n}", 260000, now - 3 * day] for n in ("containers.index", "A1", "B2")],
        "Sleeping Dogs": [["C:/Games/SleepingDogs/data/GameSlot1.sav", 58000, now - 40 * day]],
        "Stardew Valley": [[f"{stardew}/{farm}/{farm}", 2 * 1024**2, now - day * n]
                           for n, farm in enumerate(("Riverbend_311", "Hilltop_207"), 1)],
    }

    def cache(root: int, rows: list[list[Any]], base: str, age: int = 0) -> str:
        body = "".join(
            f'"{r[0][len(base) + 1:]}" {{ "root" "{root}" "size" "{r[1]}" "localtime" "{r[2] - age}" "remotetime" "1" }}'
            for r in rows
        )
        return f'"0" {{ {body} }}'

    roaming = f"{home}/AppData/Roaming"
    return build_save_list({
        "engine": "ludusavi",
        "files": files,
        "steam": {
            f"{user}/413150/remotecache.vdf": cache(4, files["Stardew Valley"], roaming),
            f"{user}/2379780/remotecache.vdf": cache(4, files["Balatro"], roaming, day),
            f"{user}/1091500/remotecache.vdf": cache(9, files["Cyberpunk 2077"][1:], f"{home}/Saved Games"),
        },
        "emulators": [[f"D:/Emulation/saves/retroarch/{n}.srm", 32768, now - day * n] for n in range(1, 9)],
    })


def demo_steam_times() -> dict[str, Any]:
    """What Steam noted about the sample games. It knows nothing about the one from Xbox."""
    now = int(time.time())
    return {"accounts": [{"413150": [now - 86400, 212 * 60], "1091500": [now - 60, 63 * 60 + 20]}], "manifests": {}, "unreadable": 0}


def new_demo_old_backups() -> list[dict[str, Any]]:
    def one(name: str, kind: str, days: int, games: list[str], files: int, size: int) -> dict[str, Any]:
        made = datetime.now().astimezone() - timedelta(days=days)
        return {
            "snapshot_id": name, "kind": kind, "created_at": made.isoformat(timespec="seconds"), "size_bytes": size,
            "game_count": len(games), "file_count": files, "games": games,
        }

    automatic = one("Auto_sample", "automatic", 1, ["Stardew Valley"], 6, 4 * 1024**2)
    automatic |= {"reason": "mods", "forever": False, "keep_until": int(datetime.now().astimezone().timestamp()) + 6 * 86400, "mods": []}
    return [
        automatic,
        one("EmuDeckSaves_sample.zip", "emudeck_zip", 9, ["EmuDeck Saves"], 12, 256 * 1024),
        one("pre_restore_sample", "pre_restore", 16, ["Stardew Valley"], 6, 4 * 1024**2),
    ]


def new_demo_backups() -> dict[str, dict[str, Any]]:
    """Two games backed up before the sample saves were last played, or not played since."""
    at = int(time.time() - 2.5 * 86400)
    return {name: {"at": at, "single_saves": False} for name in ("Hades", "Stardew Valley")}


def new_demo_nexus_links() -> list[dict[str, Any]]:
    """One mod sent from Nexus Mods, so Preview Mode can show how that works."""
    return [
        {
            "id": "stardewvalley-2400-1", "domain": "stardewvalley", "mod_id": 2400, "name": "Sample mod",
            "received_at": "2026-12-21T12:00:00-05:00", "expired": False,
        }
    ]


def demo_update_status(version: str, *, found: bool) -> dict[str, Any]:
    """A made-up newer version, so Preview Mode can show what Get Updates does once someone asks for it."""
    major, minor = (version.split(".") + ["0", "0"])[:2]
    return {
        "ok": True,
        "version": version,
        "newest": f"{major}.{int(minor) + 1}.0" if found else "",
        "left_version": "",
        "available": found,
        "news": "This is a sample.\n\n- What is new is listed here, in plain words.\n- Nothing is installed in Preview Mode.",
        "size": 2_400_000,
        "checked_at": 0,
        "kind": "folder",
        "can_update": True,
        "problem": "",
        "download_page": "",
        "last_result": None,
        "finishing": False,
        "checking": False,
    }


def demo_earlier_versions(version: str) -> list[dict[str, Any]]:
    news = "This is a sample.\n\n- What was new in that version is listed here."
    return [
        {"version": v, "date": day, "news": news, "size": 2_400_000}
        for v, day in (("1.2.0", "2026-12-24"), ("1.1.4", "2026-12-23")) if v != version
    ]


def demo_battery(charge: int, collected_at: str) -> dict[str, Any]:
    bat_summary = {
        "battery_id": "ASUS-RC72LA-80WH",
        "chemistry": "LiP",
        "design_capacity_mwh": 80000,
        "full_charge_capacity_mwh": 78400,
        "health_pct": 98.0,
        "wear_pct": 2.0,
        "cycle_count": 24,
        "estimated_charge_remaining": charge,
        "battery_status": 1,
        "battery_status_label": "On battery",
        "on_ac": False,
        "battery_care_80_likely": False,
        "calibration_note": "",
    }
    sleep_summary = {
        "bag_safety_status": "protected",
        "bag_safety_explanation": evaluate_bag_safety(
            power_button_hibernate=True, rtcwake_dc_index=0, wake_timers=[],
            all_schemes_rtcwake_disabled=True, hibernate_available=True,
        )[1],
        "hibernate_available": True,
        "power_button_hibernate": True,
        "rtcwake_dc_index": 0,
        "rtcwake_ac_index": 2,
        "rtcwake_dc_mode": "disabled",
        "rtcwake_ac_mode": "important_only",
        "wake_timers": [],
        "wake_timers_readable": True,
        "has_windows_update_wake_timer": False,
        "last_wake": {
            "wake_history_count": 0,
            "wake_source_count": 0,
            "source_type": "",
            "summary": "Windows has no record of it waking by itself.",
            "raw": "",
        },
        "power_requests": {
            "categories": {
                "display": [],
                "system": [],
                "awaymode": [],
                "execution": [],
                "perfboost": [],
                "activelockscreen": [],
            },
            "active_count": 0,
            "has_active_requests": False,
        },
    }
    return {
        "ok": True,
        "collected_at": collected_at,
        "error": "",
        **bat_summary,
        **sleep_summary,
        "battery": bat_summary,
        "sleep": sleep_summary,
    }


def demo_computers() -> list[dict[str, Any]]:
    now = time.time()
    return [
        {"fingerprint": "SHA256:" + "A" * 43, "comment": "ally-companion-macos", "name": "My laptop",
         "last_seen": now, "from_app": True, "this_one": True, "can_remove": False},
        {"fingerprint": "SHA256:" + "B" * 43, "comment": "ally-companion-windows", "name": "Gaming PC",
         "last_seen": now - 2 * 86400, "from_app": True, "this_one": False, "can_remove": True},
    ]


def demo_processes(collected_at: str) -> dict[str, Any]:
    return {
        "ok": True,
        "collected_at": collected_at,
        "processes": [
            {
                "pid": 14820,
                "process_name": "Cyberpunk2077.exe",
                "process_stem": "cyberpunk2077",
                "window_title": "Cyberpunk 2077",
                "responding": False,
                "memory_mb": 6420.5,
                "session_id": 1,
                "is_known_game_or_launcher": True,
                "exe_path": "C:\\Program Files (x86)\\Steam\\steamapps\\common\\Cyberpunk 2077\\bin\\x64\\Cyberpunk2077.exe",
            }
        ],
        "counts": {"total": 1, "unresponsive": 1, "known_games_or_launchers": 1},
    }


def demo_travel(charge: int, volumes: list[dict[str, Any]]) -> dict[str, Any]:
    return evaluate_travel_readiness(
        {
            "now_epoch": time.time(),
            "battery_percent": charge,
            "on_ac": False,
            "pbutton_all_hibernate": True,
            "hibernate_available": True,
            "rtcwake_dc": 0,
            "active_wake_timers": [],
            "volumes": volumes,
            "steam": {
                "steam_installed": True,
                "vdf_found": True,
                "user_count": 1,
                "most_recent_remember_password": True,
                "any_remember_password": True,
                "most_recent_wants_offline": False,
            },
            "latest_backup_epoch": time.time() - 3600.0,
            "rustdesk_running": False,
            "active_downloads": [],
        }
    )
